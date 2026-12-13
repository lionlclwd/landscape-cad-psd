"""Partition a selected CAD planting face into shared-edge flower drifts. Design in metres."""
import argparse
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import re
import tempfile

import ezdxf
from ezdxf import path as cadpath
import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, polygonize, unary_union

from border_detail import add_detail
from flower_patch_geometry import PlantingLimits, cubic_radius, fair_curve, seam_limits
from ground_patterns import common_lines, index_cubics, polygons
from offline_grading import spline_data
from turtleback import native_knots

APP = "ISLAND_FLOWER"
NODE_GRID_M = 1e-9
FORMS = json.loads((Path(__file__).resolve().parents[1] / "references/island-flower-forms.json").read_text("utf8"))


def host_plane(entity, metres):
    if entity.dxftype() == "HATCH":
        paths = [cadpath.from_hatch_boundary_path(p, entity.ocs(), elevation=entity.dxf.elevation.z)
                 for p in entity.paths.rendering_paths(entity.dxf.hatch_style)]
    elif entity.dxftype() in ("LWPOLYLINE", "POLYLINE", "SPLINE"):
        paths = [cadpath.make_path(entity)]
    else:
        raise ValueError("花境需要已核对的闭合种植面或闭合圈线")
    rings = []
    levels = []
    for path in paths:
        if not path.is_closed:
            raise ValueError("花境边界未闭合")
        points = np.asarray([tuple(p) for p in path.flattening(.0005/metres, segments=8)]) * metres
        levels.extend((points[:, 2].min(), points[:, 2].max()))
        ring = Polygon(points[:,:2])
        if not ring.is_valid or not ring.area:
            raise ValueError("花境边界自交或退化")
        if any(ring.boundary.intersects(other.boundary) for other in rings):
            raise ValueError("花境外圈和内孔须各自闭合，不能相交")
        rings.append(ring)
    if not levels or np.ptp(levels) > 1e-7:
        raise ValueError("花境范围须在同一个水平面")
    # Even nesting is planted and odd nesting is a hole, independent of ring order.
    result = Polygon()
    for ring in rings:
        result = result.symmetric_difference(ring)
    if result.geom_type != "Polygon" or result.is_empty or not result.is_valid:
        raise ValueError("请选择一个连续绿岛，分离的岛体按各自的走向配植")
    return result, levels[0] / metres


def host_polygon(entity, metres):
    return host_plane(entity, metres)[0]


class IslandFrame:
    def __init__(self, host, view_from, bearing):
        self.outline = Polygon(host.exterior)
        self.origin = np.array(host.centroid.coords[0])
        if bearing is None:
            edges = np.diff(np.array(host.minimum_rotated_rectangle.exterior.coords), axis=0)
            axis = max(edges, key=np.linalg.norm)
            if axis[0] < 0 or (axis[0] == 0 and axis[1] < 0):
                axis = -axis
        else:
            angle = math.radians(bearing)
            axis = np.array([math.cos(angle), math.sin(angle)])
        self.along = axis / np.linalg.norm(axis)
        self.back = np.array([-self.along[1], self.along[0]])
        if view_from is not None and (np.asarray(view_from)-self.origin) @ self.back > 0:
            self.back *= -1
        local = (np.array(host.exterior.coords)-self.origin) @ np.column_stack((self.along,self.back))
        self.low = local.min(axis=0)
        self.high = local.max(axis=0)
        self.span = self.high-self.low

    def point(self, u, v):
        # Follow the island's changing depth. Extrapolate the end guides past its tips.
        cut = self.origin + (self.low[0]+np.clip(u,.015,.985)*self.span[0])*self.along
        cross = LineString([cut+(self.low[1]-1)*self.back, cut+(self.high[1]+1)*self.back])
        coords = shapely.get_coordinates(cross.intersection(self.outline))
        depths = (coords-self.origin) @ self.back
        return (self.origin+(self.low[0]+u*self.span[0])*self.along
                +(depths.min()+v*np.ptp(depths))*self.back)


def _cut(parent, guides, normal, reach, limits):
    if normal is not None:
        axis = np.array([-normal[1], normal[0]])
        if (np.subtract(guides[-1],guides[0])) @ axis < 0:
            axis = -axis
        guides = list(guides)
        for end, direction in ((0,-axis),(-1,axis)):
            anchor = np.asarray(guides[end])
            remainder = LineString([anchor,anchor+reach*direction]).intersection(parent)
            if remainder.length > 1e-7:
                extent = ((shapely.get_coordinates(remainder)-anchor) @ direction).max()
                extension = anchor + (extent+.5*limits.width)*direction
                guides.insert(0 if end==0 else len(guides),extension)
    curves, steps, points = fair_curve(guides, limits.radius)
    # Use GEOS's own precision model for the curve index and the later T junctions.
    # Two nearly identical parameters on a trimmed cubic can otherwise form a tiny loop.
    points = shapely.get_coordinates(shapely.set_precision(shapely.points(points), NODE_GRID_M))
    if normal is None:
        # A return meets the same side twice; its closing chord is outside the island.
        mask = Polygon(points)
    else:
        first, last = points[0]-reach*axis, points[-1]+reach*axis
        mask = Polygon(np.vstack([first, points, last, last-reach*normal, first-reach*normal]))
    if not mask.is_valid:
        return None, curves, steps, points
    return (parent.intersection(mask), parent.difference(mask)), curves, steps, points


def fitted_cut(parent, guides, normal, reach, edges, limits):
    """Keep both sides plantable; try turning the cut towards a nearby edge before omitting it."""
    proposal = _cut(parent, guides, normal, reach, limits)
    halves, _, _, points = proposal
    larger = int(halves is not None and halves[1].area > halves[0].area)
    inside = LineString(points).intersection(parent)
    segments = [g for g in shapely.get_parts(inside) if g.geom_type=="LineString" and g.length > 1e-6]
    for trim in (0., .16, .29):
        if trim:
            if normal is None or not segments:
                break
            line = max(segments,key=lambda g:g.length)
            probes = [line.interpolate(f,normalized=True) for f in (trim,1-trim)]
            ends = []
            for probe in probes:
                anchor = np.array(nearest_points(probe,parent.boundary)[1].coords[0])
                delta = anchor-np.array(probe.coords[0])
                ends.append(anchor+delta/max(np.linalg.norm(delta),1e-8)*limits.width)
            mid = [line.interpolate(f,normalized=True).coords[0] for f in (trim,.4,.6,1-trim)]
            proposal = _cut(parent,[ends[0],*mid,ends[1]],normal,reach,limits)
        halves, curves, steps, points = proposal
        if halves is not None and all(limits.fits(p) for p in halves) and min(cubic_radius(c) for c in curves)>=limits.radius:
            index_cubics(curves,steps,points,edges)
            return halves, larger
    return None, larger


def band_drifts(host, spec, frame, reach, edges, limits):
    spine_uv = spec.get("spine", [(-.09,1.14),(.08,.93),(.24,.41),(.41,.52),(.55,.69),(.72,.38),
                                 (.84,.44),(.94,.80),(1.09,1.13)])
    front = spec.get("front_cuts", [(.18,.071,.058),(.42,-.083,-.035),(.74,.060,.045)])
    back = spec.get("back_cuts", [(.26,-.067,.035),(.58,.085,-.030),(.85,-.059,.050)])
    pair, _ = fitted_cut(host,[frame.point(u,v) for u,v in spine_uv],frame.back,reach,edges,limits)
    if pair:
        sides = (("front",pair[0],front,spec["front_plants"]),("back",pair[1],back,spec["back_plants"]))
    else:
        sides = (("whole",host,front,list(dict.fromkeys(spec["front_plants"]+spec["back_plants"]))),)
    drifts = defaultdict(list)
    for side, remaining, cuts, names in sides:
        index = 0
        for station,bow,lean in cuts:
            end = np.interp(station,*np.asarray(spine_uv).T)
            start = 1. if side=="back" else 0.
            if side=="whole":
                end = 1.
            guides = [frame.point(station+bow*b+lean*(s-.5),start+s*(end-start))
                      for s,b in [(-.35,-.30),(0.,0.),(.23,.7),(.55,1.),(.80,.68),(1.,0.),(1.40,-.30)]]
            pair,_ = fitted_cut(remaining,guides,frame.along,reach,edges,limits)
            if pair:
                part, remaining = pair
                drifts[names[index%len(names)]].append(part)
                index += 1
        drifts[names[index%len(names)]].append(remaining)
    return {name: unary_union(parts) for name, parts in drifts.items()}


def form_cells(host, cuts, frame, reach, edges, limits):
    cells = {"": host}
    branches = {""}
    directions = {"along":frame.back, "cross":frame.along, "return":None}
    for key, direction, guides in cuts:
        if key not in branches or direction not in directions:
            raise ValueError(f"分区 {key!r} 的分界顺序或走向无效")
        branches.remove(key)
        branches.update((key + "0", key + "1"))
        if key not in cells:
            continue
        guide_points = np.asarray(guides,dtype=float)
        if guide_points.ndim != 2 or guide_points.shape[1] != 2 or len(guide_points) < 2 or not np.isfinite(guide_points).all():
            raise ValueError(f"分区 {key!r} 至少需要两组有效的导点坐标")
        points = [frame.point(u, v) for u, v in guide_points]
        parent = cells.pop(key)
        halves,larger = fitted_cut(parent,points,directions[direction],reach,edges,limits)
        if halves:
            cells[key + "0"], cells[key + "1"] = halves
        else:
            cells[key + str(larger)] = parent
    return cells


def node_cells(host, cells):
    # Insert every T junction on both sides before extracting the shared splines.
    network = shapely.union_all([p.boundary for p in cells.values()], grid_size=NODE_GRID_M)
    by_key = defaultdict(list)
    for cell in polygonize(network):
        interior = cell.representative_point()
        if host.covers(interior):
            key = next((k for k, region in cells.items() if region.covers(interior)), None)
            if key is None:
                if cell.area < 1e-10:
                    continue
                raise ValueError("分区接点未闭合，请核对种植面")
            by_key[key].append(cell)
    return {key: unary_union(by_key[key]) for key in cells}


def plant_cells(cells, frame, spec, stock_by_name):
    front, back = spec["front_plants"], spec["back_plants"]
    palette = list(dict.fromkeys(front + back))
    labels = dict(spec.get("plant_by_cell", {}))
    if labels.keys() - cells.keys() or set(labels.values()) - set(palette):
        raise ValueError("分区指定须使用本画法的分区编号和已登记花材")
    neighbours = {key: set() for key in cells}
    keys = list(cells)
    available = {key: [name for name in palette if stock_by_name[name].fits(cells[key])] for key in keys}
    for key in keys:
        if not available[key] or (key in labels and labels[key] not in available[key]):
            raise ValueError(f"分区 {key} 的株距或可种宽度不足，请调整花材或分界")
    for i, key in enumerate(keys):
        for other in keys[i+1:]:
            if cells[key].boundary.intersection(cells[other].boundary).length > 1e-7:
                neighbours[key].add(other)
                neighbours[other].add(key)

    def used(key):
        return {labels[n] for n in neighbours[key] if n in labels}

    while len(labels) < len(keys):
        key = max((k for k in keys if k not in labels),
                  key=lambda k: (-len(available[k]), len(used(k)), len(neighbours[k]), cells[k].area))
        center = np.asarray(cells[key].representative_point().coords[0])
        station = ((center - frame.origin) @ frame.along - frame.low[0]) / frame.span[0]
        in_front = (center - frame.point(station, .5)) @ frame.back <= 0
        preferred = front if in_front else back
        used_here = used(key)
        labels[key] = min(available[key], key=lambda name: (name in used_here, name not in preferred,
                                                            list(labels.values()).count(name)))
    by_name = defaultdict(list)
    for key, poly in cells.items():
        by_name[labels[key]].append(poly)
    return {name: unary_union(parts) for name, parts in by_name.items()}


def partition_island(host, spec):
    if spec.get("mode", "natural") != "natural" or "modules" in spec:
        raise ValueError("灌木绿岛花境请用自然式参数，按岛形选择 form 或提交项目分界 cuts")
    for side in ("front_plants", "back_plants"):
        names = spec.get(side)
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.strip() for n in names):
            raise ValueError("请用列表登记观赏面和后侧的花材")
    frame = IslandFrame(host, spec.get("view_from_m"), spec.get("bearing_deg"))
    palette = dict.fromkeys(spec["front_plants"] + spec["back_plants"])
    stock_by_name = {name: PlantingLimits.from_spec(spec, name) for name in palette}
    limits = min(stock_by_name.values(), key=lambda stock: stock.spacing)
    if not limits.fits(host):
        raise ValueError("原种植面自身的宽度、收尾或排株容量不足，请核对可种范围和项目株距")
    edges = {}
    reach = 3 * np.linalg.norm(frame.span)
    form = spec.get("form")
    if form is not None or "cuts" in spec:
        if form is not None and form not in FORMS:
            raise ValueError("form 须从七种自然式绿岛画法中选取")
        if any(key in spec for key in ("spine", "front_cuts", "back_cuts")):
            raise ValueError("请指定一套自然式花团分界")
        cuts = spec["cuts"] if "cuts" in spec else FORMS[form]["cuts"]
        cells = form_cells(host, cuts, frame, reach, edges, limits)
        drifts = plant_cells(node_cells(host, cells), frame, spec, stock_by_name)
    else:
        band_limits = max(stock_by_name.values(), key=lambda stock: stock.spacing)
        drifts = node_cells(host, band_drifts(host, spec, frame, reach, edges, band_limits))
    faces = [(name, p) for name, drift in drifts.items() for p in polygons(drift)]
    if not all(stock_by_name[name].fits(p) for name,p in faces):
        raise ValueError("分种合并后未通过可种宽度、窄尾和排株核对，请调整分界或花材组合")
    union = unary_union([p for _,p in faces])
    if union.symmetric_difference(host).area > 1e-6 or sum(p.area for _,p in faces)-union.area > 1e-6:
        raise ValueError("种植面积与绿岛范围不符")
    seams, indexed = common_lines(faces,edges,fit_chord=True)
    for seam in seams:
        radius,turn = seam_limits(seam["knots"],seam["closed"])
        if radius < limits.radius or turn > 2:
            raise ValueError("裁切后的分界出现过紧转弯或折点，请调整该处导线或合并分区")
    zones = []
    for i,(name,part) in enumerate(faces,1):
        stock = stock_by_name[name]
        capacity = stock.capacity(part)
        zones.append(dict(id=f"{spec['host']}-{i:02}",species=name,shape=part,tier=1,capacity=capacity,spacing_m=stock.spacing,
                          knots=[native_knots(r,indexed,fit_chord=True) for r in (part.exterior,*part.interiors)]))
    return frame.along, zones, seams


def update_area_schedule(model, factor):
    """Update the skill's own shrub area table, which stores its rows as plain TEXT."""
    notes = list(model.query('TEXT[layer=="SCHEDULE"]'))
    headers = [n for n in notes if n.dxf.text == "灌木及地被　方案面积 / m²"]
    if len(headers) != 1:
        return "check_project_table"
    header = headers[0].dxf.insert
    column = sorted((n for n in notes if abs(n.dxf.insert.x-header.x)*factor < .001
                     and n.dxf.insert.y < header.y), key=lambda n:-n.dxf.insert.y)
    rows = []
    for n in column:
        match = re.fullmatch(r"(.+?)　[\d.]+ m²", n.dxf.text)
        if match is None:
            break
        rows.append((match[1], n))
    if not rows:
        return "check_project_table"
    totals = defaultdict(float)
    for h in model.query("HATCH"):
        if h.has_xdata("SHRUB_SPECIES"):
            plant = h.get_xdata("SHRUB_SPECIES")[0].value
        elif h.has_xdata(APP) and h.get_xdata(APP)[0].value == "patch":
            plant = h.get_xdata(APP)[3].value
        else:
            continue
        totals[plant] += host_polygon(h, factor).area
    for plant, note in rows:
        note.dxf.text = f"{plant}　{totals.pop(plant, 0.):.2f} m²"
    last = rows[-1][1]
    spacing = header.y - rows[0][1].dxf.insert.y
    for note in column[len(rows):]:
        note.translate(0, -spacing*len(totals), 0)
    for i,(plant,area) in enumerate(totals.items(), 1):
        note = last.copy()
        note.dxf.text = f"{plant}　{area:.2f} m²"
        note.translate(0, -i*spacing, 0)
        model.add_entity(note)
    return "updated"


def draw(doc, spec):
    factor = {4:.001,6:1.}.get(doc.units)
    if doc.units == 0:
        factor = {"m":1.,"mm":.001}.get(spec.get("units"))
    if factor is None or ("units" in spec and {"m":1., "mm":.001}.get(spec["units"]) != factor):
        raise ValueError("花境图纸支持 m、mm。无单位时请在简报中指定，与已登记单位冲突时请核图")
    model = doc.modelspace()
    handle = spec["host"].upper()
    entity = doc.entitydb.get(handle)
    if entity is None or entity.dxf.owner != model.block_record_handle or entity.has_xdata(APP):
        raise ValueError("请选模型空间中已核对的原始种植面")
    host, level = host_plane(entity,factor)
    along,zones,seams = partition_island(host,spec)
    parent_species = entity.get_xdata("SHRUB_SPECIES")[0].value if entity.has_xdata("SHRUB_SPECIES") else ""
    for name in (APP,"LANDSCAPE"):
        if name not in doc.appids:
            doc.appids.new(name)
    for name,aci in [("FLOWER-AREA",8),("FLOWER-JOINT",7),("FLOWER-SOURCE",8),("BED-EDGE",7),
                     ("BED-JOINT",7),("BED-NOTE",7),("BED-LEADER",8),("BED-DIM",8),("BED-PATTERN",8),("BED-CLOUD",8)]:
        if name not in doc.layers:
            doc.layers.new(name,dxfattribs={"color":aci})
            if name in ("FLOWER-SOURCE","BED-PATTERN","BED-CLOUD"):
                doc.layers.get(name).off()
    if "PLANT" not in doc.styles:
        doc.styles.new("PLANT",dxfattribs={"font":"simsun.ttc"})
    original_layer = entity.dxf.layer
    if entity.dxftype()=="HATCH":
        entity.dxf.layer="FLOWER-SOURCE"
        if entity.has_xdata("SHRUB_SPECIES"):
            entity.discard_xdata("SHRUB_SPECIES")
    entity.set_xdata(APP,[(1000,"source"),(1000,original_layer),(1000,parent_species)])
    order = dict(model.get_redraw_order())
    rows = []
    for z in zones:
        h = model.add_hatch(dxfattribs={"layer":"FLOWER-AREA", "elevation":(0, 0, level)})
        h.set_solid_fill(color=253,style=0)
        if color := spec.get("colors",{}).get(z["species"]):
            h.rgb=tuple(bytes.fromhex(color.lstrip("#")))
        part = z["shape"]
        for i,ring in enumerate((part.exterior,*part.interiors)):
            h.paths.add_polyline_path(np.asarray(ring.coords)[:-1]/factor,is_closed=True,flags=1 if i==0 else 0)
        h.set_xdata(APP,[(1000,"patch"),(1000,handle),(1000,z["id"]),(1000,z["species"]),(1040,z["shape"].area)])
        order[h.dxf.handle]="1"
        rows.append(dict(id=z["id"],species=z["species"],area_m2=z["shape"].area,handle=h.dxf.handle,
                         capacity=z["capacity"],spacing_m=z["spacing_m"]))
    model.set_redraw_order(order.items())
    for j in seams:
        points,vector = spline_data(j["knots"],j["closed"])
        e = model.add_spline(degree=3,dxfattribs={"layer":"FLOWER-JOINT"})
        e.control_points=[(x/factor,y/factor,level) for x,y in points]
        e.knots=vector
        e.closed=j["closed"]
        e.set_xdata(APP,[(1000,"joint"),(1000,handle)])
    bed = dict(id="F-"+handle,shape=host,along=along,
               knots=[native_knots(r,{}) for r in (host.exterior,*host.interiors)])
    middle = []
    for mark in model.query('CIRCLE[layer=="TOPIARY" | layer=="SHRUB"]'):
        if mark.has_xdata("LANDSCAPE"):
            tags = [t.value for t in mark.get_xdata("LANDSCAPE")]
            xy = np.array(tuple(mark.dxf.center)[:2]) * factor
            if len(tags) >= 4 and host.covers(Point(xy)):
                middle.append(dict(id=tags[0], species=tags[1], xy=xy, height_m=float(tags[2]),
                                   crown_m=2*factor*mark.dxf.radius, form="ball" if mark.dxf.layer=="TOPIARY" else "shrub"))
    for tree in model.query('INSERT[layer=="TREE-DISPLAY"]'):
        if not tree.has_xdata("TREE_STOCK"):
            continue
        tags = list(tree.get_xdata("TREE_STOCK"))
        if len(tags) < 9 or tags[5].value != handle:
            continue
        center = Point(np.array(tuple(tree.dxf.insert)[:2]) * factor)
        matches = [i for i,z in enumerate(zones) if z["shape"].covers(center)]
        if len(matches) != 1:
            raise ValueError(f"{tags[0].value} 树心的分种面归属不唯一，请核树心与共边")
        tags[5] = (1000, rows[matches[0]]["handle"])
        tree.set_xdata("TREE_STOCK", tags)
    add_detail(doc,bed,zones,seams,middle,spline_data)
    schedule = update_area_schedule(model, factor) if parent_species else "check_project_table"
    return dict(host=handle,mode="natural",form=spec.get("form"),replaced_species=parent_species,schedule=schedule,area_m2=host.area,patches=rows,
                seams=len(seams),layout=bed["id"]+"-PLANT")


def run(source, brief, output):
    if source.resolve()==output.resolve():
        raise ValueError("请将花境方案保存为独立图纸")
    document=ezdxf.readfile(source)
    result=draw(document,json.loads(brief.read_text("utf-8-sig")))
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staged=Path(temp)/"plan.dxf"
        document.saveas(staged)
        audit=ezdxf.readfile(staged).audit()
        if audit.errors or audit.fixes:
            raise ValueError("花境图纸回读审计异常")
        os.replace(staged,output)
    return result


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    for key in ("source","brief","output"):
        ap.add_argument(key,type=Path)
    args=ap.parse_args()
    print(json.dumps(run(args.source,args.brief,args.output),ensure_ascii=False))

"""Build a clipped road network from reviewed CAD boundaries and axes, not lane assumptions."""
import math

import shapely
from ezdxf import path as cadpath
from shapely.geometry import LineString, Point, box
from shapely.ops import polygonize

from planting_design import polygons, ring_shape, shape_loops
from site_details import line_parts


def read_road_sources(doc, spec):
    owner=doc.modelspace().block_record_handle
    traces={}
    def entity(handle,layer):
        item=doc.entitydb.get(handle)
        if item is None or item.dxf.owner!=owner or item.dxf.layer!=layer:
            raise ValueError("Unverified road source "+handle)
        return item
    def trace(handles,layer):
        for handle in handles:
            item=entity(handle,layer)
            if item.dxftype() not in ("LINE","ARC","LWPOLYLINE","POLYLINE"):
                raise ValueError("Unsupported road curve "+handle)
            traces[handle]=[[point.x,point.y] for point in cadpath.make_path(item).flattening(.008,segments=6)]
    trace(spec["edges"],spec["edge_layer"])
    if spec.get("survey"):
        trace(spec["survey"],spec["survey_layer"])
    for road in spec["roads"]:
        text="".join(entity(handle,road["name_layer"]).plain_text() for handle in road["name_handles"])
        if "".join(text.split())!=road["name"]:
            raise ValueError("Changed CAD road name "+road["name"])
        trace(road["axes"],spec["axis_layer"])
    return traces


def build_road_context(spec,traces,project,frame,ppm,geom):
    view=box(*frame)
    anchors=[]
    edges=[]
    for handle in spec["edges"]:
        coords=[project(point) for point in traces[handle]]
        for end in (0,-1):
            match=next((point for point in anchors if math.dist(point,coords[end])<=.02*ppm),None)
            if match is None:
                anchors.append(coords[end])
            else:
                coords[end]=match
        edges.append(LineString(coords).intersection(view))
    graph=shapely.union_all([view.boundary,*edges],grid_size=.0001*ppm)
    road_axes={road["name"]:shapely.union_all([LineString([project(point) for point in traces[handle]])
              for handle in road["axes"]]).intersection(view) for road in spec["roads"]}
    axes=shapely.union_all(list(road_axes.values()))
    network=shapely.union_all([face for face in polygonize(graph) if face.intersection(axes).length>.02*ppm])
    if (any(axis.length<=.02*ppm for axis in road_axes.values()) or network.is_empty
            or axes.difference(network.buffer(.002*ppm)).length>.02*ppm
            or network.difference(axes.buffer(spec["max_axis_offset_m"]*ppm)).area>.02*ppm**2):
        raise ValueError("Open or unverified road corridor; check both edges and the intersection returns")
    exclusion=shapely.union_all([ring_shape(item["loops"]) for group in ("site","water_context") for item in geom.get(group,[])])
    visible=network.difference(exclusion)
    def loops(shape):
        return [ring for part in polygons(shape) if part.area>.001 for ring in shape_loops(part)]
    layers={"road_context":[dict(name="道路红线范围 · 场外可见面",loops=loops(visible),color=spec["color"])]}
    if not layers["road_context"][0]["loops"]:
        raise ValueError("No road corridor visible outside the site and water")
    if spec.get("survey"):
        survey=shapely.union_all([LineString([project(point) for point in traces[handle]]) for handle in spec["survey"]])
        ink=loops(survey.buffer(.075*ppm,cap_style="flat").intersection(visible))
        if ink:
            layers["road_survey"]=[dict(name="测绘交通线 · 原线裁切",loops=ink,color="FFFFFF")]
    paths=[]
    labels=[]
    for road in spec["roads"]:
        name=road["name"]
        point=project(road["label_m"])
        if not visible.covers(Point(point)) or road_axes[name].distance(Point(point))>spec["max_axis_offset_m"]*ppm:
            raise ValueError("Road label outside its visible corridor: "+name)
        labels.append(dict(text=name,center=point))
        paths.append(dict(name="Road_axis_"+road["axes"][0],lines=list(line_parts(road_axes[name]))))
    return layers,dict(spec=spec,frame=frame,labels=labels,paths=paths,network_m2=network.area/ppm**2,
                       visible_m2=visible.area/ppm**2,excluded_m2=network.intersection(exclusion).area/ppm**2)

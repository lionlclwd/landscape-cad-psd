"""Editable paper-space planting detail. All callout values and linework come from model geometry."""
import math

import numpy as np
import shapely
from ezdxf.enums import TextEntityAlignment
from shapely.geometry import LineString

from turtleback import flatten_knots


def add_detail(doc, bed, zones, joints, middle, spline_data):
    sheet=doc.layouts.new(bed["id"]+"-PLANT")
    sheet.page_setup(size=(297,210),margins=(8,8,8,8),units="mm")
    shape=bed["shape"]
    along=bed["along"].copy()
    if along[0]<0:
        along *= -1
    axes=np.column_stack((along,[-along[1],along[0]]))
    origin=np.asarray(shape.centroid.coords[0])
    uv=(shapely.get_coordinates(shape)-origin)@axes
    low,high=uv.min(axis=0),uv.max(axis=0)
    zoom=min(134/(high[0]-low[0]),90/(high[1]-low[1]))
    def paper(p):
        return ((np.asarray(p)-origin)@axes-(low+high)/2)*zoom+[141,94]
    def text(s, xy, size=2.4, align=TextEntityAlignment.LEFT, layer="BED-NOTE", rotation=0):
        entity = sheet.add_text(s, dxfattribs=dict(layer=layer, style="PLANT", height=size, rotation=rotation))
        return entity.set_placement(xy, align=align)

    def tag(entity, key):
        entity.set_xdata("LANDSCAPE", [(1000, key)])
        return entity

    def spline(ring,closed,layer):
        controls,vector=spline_data(ring,closed)
        e=sheet.add_spline(degree=3,dxfattribs=dict(layer=layer))
        e.control_points=[(x,y,0.) for x,y in paper(controls)]
        e.knots=vector
        e.closed=closed
    for ring in bed["knots"]:
        spline(ring,True,"BED-EDGE")
    for j in joints:
        spline(j["knots"],j.get("closed",False),"BED-JOINT")
        # Keep the dimensioned joint and the optional cloud-line symbol separate.
        knots = j["knots"]
        closed = j.get("closed", False)
        anchors = np.asarray(knots).reshape(-1, 3, 2)
        shifted = np.roll(anchors, -1, axis=0)
        if not np.any(np.abs(anchors[:, 1] - anchors[:, 2]) > 1e-7) and not np.any(
                np.abs(shifted[:, 0] - shifted[:, 1]) > 1e-7):
            continue
        vertices = flatten_knots(knots, .002)
        # Flattening treats its input as a closed path. The last vertex is
        # already the end anchor on an open joint.
        if closed:
            vertices = np.vstack((vertices, vertices[0]))
        line = LineString(paper(vertices))
        if line.length >= 3:
            count = math.ceil(line.length / 2.1)
            points = shapely.get_coordinates(shapely.line_interpolate_point(line, np.linspace(0, line.length, count+1)))
            sheet.add_lwpolyline([(*p, .20) for p in points], format="xyb", dxfattribs=dict(layer="BED-CLOUD"))
    notes=[]
    for z in zones:
        fill = tag(sheet.add_hatch(dxfattribs=dict(layer="BED-PATTERN")), z["id"])
        ring_style = ("CROSS", "ANSI31", "ANSI32")[min(2, z["tier"]-1)]
        fill.set_pattern_fill(ring_style, color=8)
        for i, ring in enumerate(z["knots"]):
            controls, vector = spline_data(ring, True)
            fill.paths.add_edge_path(flags=1 if i == 0 else 0).add_spline(control_points=paper(controls), knot_values=vector)
        inner = shapely.maximum_inscribed_circle(z["shape"], tolerance=.02)
        notes.append((paper(inner.coords[0]), z["id"], f"{z['species']}  {z['shape'].area:.2f} m²"))
    for plant in middle:
        center = paper(plant["xy"])
        radius = plant["crown_m"] * zoom / 2
        layer = "TOPIARY" if plant["form"] == "ball" else "SHRUB"
        tag(sheet.add_circle(center, radius, dxfattribs=dict(layer=layer)), plant["id"])
        if plant.get("habit") == "columnar":
            sheet.add_circle(center, radius * .55, dxfattribs=dict(layer=layer))
        notes.append((center, plant["id"], f"{plant['species']}  H{plant['height_m']:.2f} m"))
    notes.sort(key=lambda a:a[0][0])
    split=(len(notes)+1)//2
    for left,side in ((True,notes[:split]),(False,notes[split:])):
        ordered=sorted(side,key=lambda a:a[0][1])
        levels=np.linspace(39,145,len(side)) if len(side)>1 else [94]
        size = min(2.4, 78/max(1, len(side)-1))
        for y,(anchor,key,caption) in zip(levels,ordered):
            elbow=(66 if left else 216,y)
            end=(12 if left else 284,y)
            for start,finish in ((anchor,elbow),(elbow,end)):
                tag(sheet.add_line(start,finish,dxfattribs=dict(layer="BED-LEADER")), key)
            sheet.add_circle(anchor, .23, dxfattribs=dict(layer="BED-LEADER"))
            tag(text(caption, (end[0],y+.9), size,
                     align=TextEntityAlignment.LEFT if left else TextEntityAlignment.RIGHT), key)
    west, south = (low - (low+high)/2) * zoom + [141,94]
    east, north = (high - (low+high)/2) * zoom + [141,94]
    dims = (((west, 155), (west, north), (east, north), 0),
            ((east + 6, south), (east, south), (east, north), 90))
    for base, first, last, angle in dims:
        dim = sheet.add_linear_dim(base, first, last, angle=angle, dxfattribs=dict(layer="BED-DIM"),
                                   override=dict(dimtxt=2.4, dimlfac=1/zoom, dimpost="<> m", dimdec=2))
        dim.render()
    text(f"{bed['id']}   地被与花境分块",(13,178),5.)
    text(f"种植面积 {shape.area:.2f} m²     {len(zones)} 块",(13,166),3.)
    length=2 if zoom<9 else 1
    sheet.add_line((13,17),(13+length*zoom,17),dxfattribs=dict(layer="BED-EDGE"))
    text(f"{length} m",(13,20))

"""Plant-point membership, projected crowns and contour clipping on surveyed planting faces."""
from collections import Counter
import math

from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union


def construction_faces(rows):
    faces = {}
    for row in rows:
        if row["fill"]:
            face = Polygon()
            for ring in row["rings"]:
                face = face.symmetric_difference(Polygon(ring["points"]))
            faces[row["handle"]] = face
    return faces


def tree_ground(faces, plants, units_per_m=1):
    """Return every centre candidate and each positive crown intersection; keep source XY untouched."""
    names = list(faces)
    shapes = list(faces.values())
    index = STRtree(shapes)
    records = {}
    if not math.isfinite(units_per_m) or units_per_m <= 0:
        raise ValueError("Expected positive coordinate units per metre")
    for handle, xy, radius in plants:
        if handle in records or not math.isfinite(radius) or radius <= 0:
            raise ValueError(f"Invalid or repeated plant {handle}")
        point = Point(xy)
        candidates = sorted(names[i] for i in index.query(point, predicate="covered_by"))
        if not candidates:
            location = "outside"
        elif len(candidates) > 1:
            location = "multiple"
        else:
            location = "inside" if faces[candidates[0]].contains(point) else "boundary"
        crown = point.buffer(radius, quad_segs=32)
        overlaps = {}
        for i in index.query(crown, predicate="intersects"):
            area = shapes[i].intersection(crown).area / units_per_m**2
            if area > 1e-9:
                overlaps[names[i]] = round(area, 6)
        records[handle] = dict(location=location, center_faces=candidates, crown_m2=overlaps)
    return dict(plants=records, counts=dict(Counter(r["location"] for r in records.values())))


def ground_contours(terrain, project, faces):
    """Cut continuous equal-height lines to the union once, retaining holes and disjoint pieces."""
    if terrain.get("project_sha256") != project or terrain.get("unit") != "m":
        raise ValueError("Ground and terrain require the same project and metre coordinates")
    domain = unary_union(list(faces.values()))
    result = []
    for i, contour in enumerate(terrain["contours"], 1):
        line = LineString(contour["xy"])
        clipped = line.intersection(domain)
        for part in getattr(clipped, "geoms", [clipped]):
            if part.geom_type == "LineString" and part.length > 1e-8:
                result.append(dict(source=i, z_m=contour["z_m"], xy=list(map(list, part.coords))))
    return result


def contours_on_print_sheet(terrain, project, items, transform, size, filename, color):
    """Accept sheet-space planting faces; back-project before intersecting metre terrain."""
    from PIL import Image, ImageDraw
    from shapely.affinity import affine_transform
    from planting_design import ring_shape

    (sx, rx, tx), (ry, sy, ty) = transform
    if rx or ry or sx <= 0 or sy != -sx:
        raise ValueError("Expected the registered north-up print transform")
    reverse = [1/sx,0,0,1/sy,-tx/sx,-ty/sy]
    faces = {r["name"]:affine_transform(ring_shape(r["loops"]),reverse) for r in items}
    rows = ground_contours(terrain,project,faces)
    if not rows:
        return None, [], rows
    ink = Image.new("RGBA", size)
    draw = ImageDraw.Draw(ink)
    paths = []
    for i,r in enumerate(rows,1):
        points = [(sx*x+tx,sy*y+ty) for x,y in r["xy"]]
        draw.line(points, fill="#"+color.lstrip("#"), width=3)
        paths.append(dict(name=f"BedContour_{i}_{r['z_m']:.2f}",lines=[points]))
    bounds = ink.getbbox()
    if bounds is None:
        return None, [], []
    ink.crop(bounds).save(filename)
    return dict(name="地被内等高线",file=str(filename),left=bounds[0],top=bounds[1]), paths, rows

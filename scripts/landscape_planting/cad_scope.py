"""Planting workflow geometry helpers for reviewed CAD scopes."""
import math

from ezdxf.math import arc_segment_count, bulge_to_arc
from shapely import prepare
from shapely.geometry import Point, Polygon


def plan_boundary(entity, tolerance):
    if entity.dxftype() == 'LWPOLYLINE':
        vertices = list(entity.vertices_in_wcs())
        bulges = [float(point[0]) for point in entity.get_points('b')]
    elif entity.dxftype() == 'POLYLINE' and (entity.is_2d_polyline or entity.is_3d_polyline):
        vertices = list(entity.points_in_wcs())
        bulges = [vertex.dxf.get('bulge', 0.) for vertex in entity.vertices]
    else:
        raise ValueError('Unsupported project boundary: ' + entity.dxf.handle)
    if len(vertices) < 2 or any(abs(vertex.z - vertices[0].z) > 1e-6 for vertex in vertices):
        raise ValueError('Expected a horizontal project boundary: ' + entity.dxf.handle)
    direction = 1 if entity.dxf.extrusion.z >= 0 else -1
    origin = vertices[0]
    points, terms = [], []
    for first, last, bulge in zip(vertices, vertices[1:] + vertices[:1], bulges, strict=True):
        points.append((first.x, first.y))
        terms.append(((first.x-origin.x)*(last.y-origin.y) - (last.x-origin.x)*(first.y-origin.y)) / 2)
        if not bulge or first == last:
            continue
        center, start, end, radius = bulge_to_arc(first, last, bulge * direction)
        sweep = 4 * math.atan(bulge * direction)
        angle = start if sweep > 0 else end
        terms.append(radius**2 * (sweep-math.sin(sweep)) / 2)
        count = max(2, arc_segment_count(radius, abs(sweep), min(tolerance, radius)))
        for index in range(1, count):
            theta = angle + sweep * index / count
            points.append((center.x + radius * math.cos(theta), center.y + radius * math.sin(theta)))
    return points, abs(math.fsum(terms))


def frame_regions(doc, handles, scale=1.0, *, areas=None):
    regions = []
    for handle in handles:
        entity = doc.entitydb.get(handle)
        if (entity is None or entity.dxftype() not in ('LWPOLYLINE', 'POLYLINE')
                or not getattr(entity, 'is_closed', False) or entity.dxf.owner != doc.modelspace().block_record_handle):
            raise ValueError('Expected a closed model-space project boundary: ' + handle)
        points, area = plan_boundary(entity, .001 / scale)
        region = Polygon([(point[0] * scale, point[1] * scale) for point in points])
        if not region.is_valid or region.is_empty:
            raise ValueError('Invalid project boundary: ' + handle)
        prepare(region)
        regions.append(region)
        if areas is not None:
            areas[handle] = area * scale**2
    return regions


def tree_scope(doc, handles, layers, scale):
    regions = frame_regions(doc, handles, scale)
    if not regions or not layers:
        raise ValueError('Tree scope needs both frame handles and mapped tree layers')
    unique = {}
    duplicates, outside, excluded = [], [], []
    for entity in doc.modelspace().query('CIRCLE'):
        if entity.dxf.layer not in layers:
            continue
        handle = entity.dxf.handle
        layer = doc.layers.get(entity.dxf.layer)
        if (layer.is_off() or layer.is_frozen() or entity.dxf.get('invisible', 0)
                or not entity.dxf.extrusion.isclose((0, 0, 1)) or entity.dxf.radius <= 0):
            excluded.append(handle)
            continue
        center = entity.dxf.center
        point = Point(center.x * scale, center.y * scale)
        if not any(region.covers(point) for region in regions):
            outside.append(handle)
            continue
        location = (round(point.x, 6), round(point.y, 6))
        if location in unique:
            duplicates.append({'handle': handle, 'same_center_as': unique[location]})
        else:
            unique[location] = handle
    return dict(count=len(unique), handles=list(unique.values()), outside=outside,
                excluded=excluded, duplicate_centers=duplicates, layers=sorted(layers))

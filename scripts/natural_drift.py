"""Open, tangent circular planting seams on a locked or designed XYB bed, in metres."""
import math

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize

import outer_shrub_curve as curves
from shrub_linework import arc_samples, biarc_segments


def _path(vertices, closed):
    spans = []
    for first, last in zip(vertices, vertices[1:] + (vertices[:1] if closed else [])):
        segment = arc_samples(np.array(first[:2]), np.array(last[:2]), first[2], .00018)
        spans.extend(segment[:-1])
    spans.append(vertices[0 if closed else -1][:2])
    return LineString(spans)


def _landing(tangent, chord, support):
    axis = complex(*support)
    along = axis / abs(axis)
    bearing = complex(*tangent) / along
    into = complex(*chord) / along
    if abs(bearing.imag) >= math.sin(math.radians(40)) and bearing.imag * into.imag > 0:
        return tangent
    corrected = along * complex(math.copysign(math.cos(math.radians(40)), bearing.real),
                               math.copysign(math.sin(math.radians(40)), into.imag))
    return np.array([corrected.real, corrected.imag])


def flowing_chain(stations, landings=None):
    points = np.array(stations, dtype=float)
    if points.ndim != 2 or points.shape[1] != 2 or len(points) < 3 or not np.isfinite(points).all():
        raise ValueError('自然式分种线需要端点、肩部及收脚的二维坐标')
    chords = np.diff(points, axis=0)
    lengths = np.linalg.norm(chords, axis=1)
    if min(lengths) < .2:
        raise ValueError('相邻分种控制点太近，请合并')
    unit = chords / lengths[:, None]
    tangent = unit[:-1] + unit[1:]
    norms = np.linalg.norm(tangent, axis=1)
    if min(norms) < .85:
        raise ValueError('分种线折返过急，请重新定位肩部')
    tangent /= norms[:, None]
    first = 2 * (unit[0] @ tangent[0]) * unit[0] - tangent[0]
    last = 2 * (unit[-1] @ tangent[-1]) * unit[-1] - tangent[-1]
    if landings is not None:
        first = _landing(first, unit[0], landings[0])
        last = _landing(last, unit[-1], landings[-1])
    headings = np.vstack([first, tangent, last])
    vertices = []
    for start, end, before, after in zip(points, points[1:], headings, headings[1:]):
        first_half, second_half = biarc_segments(start, end, before, after)
        if abs(first_half[1] - second_half[1]) < 1e-8:
            vertices.append((*start, math.tan(2 * math.atan(first_half[1]))))
        else:
            vertices.extend([(*anchor, bulge) for anchor, bulge in (first_half, second_half)])
    vertices.append((*points[-1], 0.))
    return vertices


def partition_bed(outer_xyb, guides, *, snap_m=1., min_area_m2=3.6, min_width_m=1.2):
    """Join each open stroke to the perimeter or an earlier stroke. Never invent a parallel inset."""
    if not all(math.isfinite(value) and value > 0 for value in (snap_m, min_area_m2, min_width_m)):
        raise ValueError('自然式分种需正的端点捕捉距离、可种面积及宽度')
    contours = [list(map(tuple, outer_xyb))]
    outer = _path(contours[0], True)
    if not outer.is_ring:
        raise ValueError('外圈必须闭合且无自交')
    nodes = set()
    for number, guide in enumerate(guides, 1):
        points = list(guide)
        if len(points) < 3:
            raise ValueError('每条分种线至少布置三个点')
        landings = []
        for stop in (0, -1):
            target = Point(points[stop])
            supports = [_path(vertices, index == 0) for index, vertices in enumerate(contours)]
            owner = min(range(len(supports)), key=lambda index: supports[index].distance(target))
            support = supports[owner]
            if target.distance(support) > snap_m:
                raise ValueError(f'第 {number} 笔收头未接近边线')
            station = support.project(target)
            pin = support.interpolate(station).coords[0]
            before = support.interpolate(max(0.,station - .025)).coords[0]
            after = support.interpolate(min(support.length,station + .025)).coords[0]
            landings.append(np.subtract(after, before))
            contours[owner], snapped = curves.split_at_pins(contours[owner], [pin], .00021, closed=owner == 0)
            points[stop] = snapped[pin]
            if any(math.dist(previous, points[stop]) < .35 for previous in nodes):
                raise ValueError(f'第 {number} 笔收头过近，避免多线挤成一点')
            nodes.add(points[stop])
        chain = flowing_chain(points, landings)
        stroke = _path(chain, False)
        if not stroke.is_simple or stroke.is_ring:
            raise ValueError(f'第 {number} 笔分种线回折或自交')
        contours.append(chain)
    linework = []
    for index, vertices in enumerate(contours):
        path = _path(vertices, index == 0)
        if index == 0:
            bed = Polygon(path)
        elif not bed.covers(path):
            raise ValueError(f'第 {index} 笔越过外圈')
        coords = list(path.coords)
        start = 0
        for position, coord in enumerate(coords[1:], 1):
            if coord in nodes or position == len(coords)-1:
                linework.append(LineString(coords[start:position+1]))
                start = position
    faces = list(polygonize(linework))
    if len(faces) != len(contours) or abs(sum(face.area for face in faces)-bed.area) > 1e-6:
        raise ValueError('分种线交叉或断开，不能形成连续可丈量的分区')
    for face in faces:
        if not face.is_valid or face.area < min_area_m2 or face.buffer(-min_width_m / 2).is_empty:
            raise ValueError(f'分种片面积或可容宽度不足：{face.area:.2f} m²')
    return dict(outer=contours[0], seams=contours[1:], shape=bed, faces=faces)

"""Build planting and lawn edges from reviewed occupied and open ground."""
import math

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, shape

from .ground_patterns import polygons


def parse_spaces(spaces, domain):
    if not isinstance(spaces, (list, tuple)):
        raise ValueError('spaces 须为已核实的空间面列表')
    result, seen = [], set()
    for entry in spaces:
        if not isinstance(entry, dict) or set(entry) != {'id', 'role', 'geometry'}:
            raise ValueError('spaces 每个空间须给 id、role、geometry')
        name, role, geometry = entry['id'], entry['role'], entry['geometry']
        if not isinstance(name, str) or not name.strip() or name in seen:
            raise ValueError('spaces 需要非空且唯一的 id')
        seen.add(name)
        if role not in ('bed', 'lawn'):
            raise ValueError(f'{name} 的 role 须为 bed（须覆盖）或 lawn（须留草）')
        if not isinstance(geometry, dict) or geometry.get('type') not in ('Polygon', 'MultiPolygon'):
            raise ValueError(f'{name} 的 geometry 须为米制 Polygon 或 MultiPolygon')
        try:
            patch = shape(geometry)
        except (TypeError, IndexError, KeyError, ValueError, shapely.errors.GEOSException) as error:
            raise ValueError(f'{name} 空间面无法读取') from error
        if patch.is_empty or not patch.is_valid or patch.has_z or not np.isfinite(shapely.get_coordinates(patch)).all():
            raise ValueError(f'{name} 需要有效的二维空间面')
        if not domain.buffer(1e-8).covers(patch):
            raise ValueError(f'{name} 空间面超出净域或与扣除区冲突')
        result.append((name, role, patch))
    return result


def space_audit(spaces, bed):
    rows = []
    for name, role, patch in spaces:
        violation = patch.difference(bed) if role == 'bed' else patch.intersection(bed)
        if violation.area > 1e-8:
            raise ValueError(f'{name} 空间控制未满足：{role} 差额 {violation.area:.6f} m²')
        rows.append(dict(id=name, role=role, area_m2=round(patch.area, 6), violation_m2=round(violation.area, 9)))
    return rows


def _stations(start, end):
    return np.linspace(start, end, min(1601, max(65, math.ceil(round(end - start, 8) / .18) + 1)))


def _limits(stations, spaces, origin, basis):
    """Cover each entire strip, including objects narrower than the station interval."""
    lower = np.full(len(stations), -np.inf)
    upper = np.full(len(stations), np.inf)
    for name, role, patch in spaces:
        local = shapely.transform(patch, lambda coords: (coords - origin) @ basis)
        left, bottom, right, top = local.bounds
        indices = np.flatnonzero((stations[:-1] < right - 1e-8) & (stations[1:] > left + 1e-8))
        strips = shapely.box(stations[indices], bottom - 1, stations[indices + 1], top + 1)
        bounds = shapely.bounds(shapely.intersection(strips, local))
        for offset in (0, 1):
            stops = indices + offset
            if role == 'lawn':
                lower[stops] = np.fmax(lower[stops], bounds[:, 3])
            else:
                upper[stops] = np.fmin(upper[stops], bounds[:, 1])
        if np.any(lower >= upper - 1e-7):
            raise ValueError(f'{name} 处的留草与种植要求在同一断面冲突，请调整方向或分段')
    return lower, upper


def _smooth(values, sigma):
    reach = min(len(values) - 1, math.ceil(3 * sigma))
    weights = np.exp(-.5 * (np.arange(-reach, reach + 1) / sigma) ** 2)
    return np.convolve(np.pad(values, reach, mode='edge'), weights / weights.sum(), mode='valid')


def _response(stations, limits, reach, *, balance_area=False):
    lower, upper = limits
    pitch = stations[1] - stations[0]
    active = np.flatnonzero(np.isfinite(lower) | np.isfinite(upper))
    distance = (stations[:, None] - stations[active]) / reach
    if balance_area:
        opposed = np.where(np.isfinite(lower[active]), np.isfinite(upper[:, None]), np.isfinite(lower[:, None]))
        separation = np.min(abs(distance), where=opposed, axis=0, initial=1.)
        distance /= np.clip(separation + .25, .55, 1.)
    scales = .39 * np.power(.68, np.arange(5))
    kernels = [np.exp(-.5 * (distance / scale) ** 2) for scale in scales]

    def deflect(base, reserve):
        if not len(active):
            return base
        margin = np.minimum(reserve, .4 * (upper - lower))
        curve = base
        for scale, kernel in zip(scales, kernels):
            if curve is not base:
                curve = base + _smooth(curve - base, .55 * scale * reach / pitch)
            delta = np.clip(curve, lower + margin, upper - margin) - curve
            correction = kernel * delta[active]
            curve = curve + correction.max(axis=1, initial=0.) + correction.min(axis=1, initial=0.)
        return np.clip(curve, lower + margin, upper - margin)

    return deflect


def site_beds(poly, cover, along, back, spaces, tolerance):
    """Balance area against a quiet section trend without prescribing any crests."""
    constraints = parse_spaces(spaces, poly)
    origin = np.asarray(poly.centroid.coords[0])
    basis = np.column_stack((along, back))
    local = shapely.transform(poly, lambda coords: (coords - origin) @ basis)
    left, bottom, right, top = local.bounds
    stations = _stations(left, right)
    height = top - bottom
    reach = min((right - left) * .48, max(3., 2.6 * math.sqrt(height)))
    inset = min(1e-6, .01 * (stations[1] - stations[0]))
    probes = np.clip(stations[:, None] + [-inset, inset], left + inset, right - inset).ravel()
    sections = shapely.linestrings(np.stack([np.column_stack((probes, np.full_like(probes, level)))
                                             for level in (bottom - 1, top + 1)], axis=1))
    bounds = shapely.bounds(shapely.intersection(sections, local)).reshape(-1, 2, 4).mean(axis=1)
    trend = bounds[:, 1] * cover + bounds[:, 3] * (1 - cover)
    trend = _smooth(trend, .32 * reach / (stations[1] - stations[0]))
    limits = _limits(stations, constraints, origin, basis)
    respond = _response(stations, limits, reach, balance_area=True)
    target = poly.area * cover
    for reserve in (min(height * .01, 3 * tolerance), 0.):
        low, high = -2 * height, 2 * height
        for _ in range(40):
            shift = (low + high) / 2
            curve = respond(trend + shift, reserve)
            cap = max(top, curve.max()) + 1
            strip = Polygon([*zip(stations, curve), (right, cap), (left, cap)])
            clipped = local.intersection(strip)
            if abs(clipped.area - target) <= max(1e-8, poly.area * 1e-9):
                bed = shapely.transform(clipped, lambda coords: coords @ basis.T + origin)
                parts = [part for part in polygons(bed) if part.area > 1e-9]
                return parts, dict(spaces=space_audit(constraints, bed), planted_m2=bed.area, target_m2=target,
                                   component_count=len(parts), reach_m=round(reach, 3))
            if clipped.area > target:
                low = shift
            else:
                high = shift
    raise ValueError('空间约束与目标覆盖率 cover 无法同时满足，请调整面积或分区')


def space_front(domain, back, gesture, lawn):
    """Create a provisional guide from measured space, leaving the two hard contacts fixed."""
    spaces = parse_spaces(lawn['spaces'], domain)
    if not spaces:
        raise ValueError('空间控线需要非空 spaces')
    origin = np.asarray(back[0])
    span = math.dist(back[0], back[-1])
    along = (np.asarray(back[-1]) - origin) / span
    normal = np.array([-along[1], along[0]])
    stations = _stations(0., span)
    if gesture is None:
        depth = lawn.get('depth_m')
        if type(depth) not in (float, int) or not 0 < depth < math.inf:
            raise ValueError('空间控线未给 free 时须指定正数 depth_m')
        if abs((np.asarray(back) - origin) @ normal).max() > .001:
            raise ValueError('折转贴边请给 free 大势引导点，不能用直边 depth_m')
        middle = origin + .5 * span * along
        if domain.contains(Point(middle + .002 * normal)):
            normal = -normal
        run = min(span / 2, depth)
        tail = np.maximum(0., 1 - np.minimum(stations, span - stations) / run)
        base = -depth * np.sqrt(1 - tail**2)
    else:
        if 'depth_m' in lawn:
            raise ValueError('空间控线的 free 和 depth_m 只选一种')
        if not Polygon([*gesture.coords, *back[-2:0:-1]]).exterior.is_ccw:
            normal = -normal
        local = (np.asarray(gesture.coords) - origin) @ np.column_stack((along, normal))
        if np.min(np.diff(local[:, 0])) < -.001:
            raise ValueError('空间控线的 free 沿贴边弦向折返，请分岸或调整大势引导点')
        base = np.interp(stations, local[:, 0], local[:, 1])
        depth = max(1., float(np.ptp(local[:, 1])))
    basis = np.column_stack((along, normal))
    limits = _limits(stations, spaces, origin, basis)
    if np.any(limits[0][[0, -1]] > 0) or np.any(limits[1][[0, -1]] < 0):
        raise ValueError('空间要求占用固定接脚，需留口时请断开贴边段')
    reach = min(.48 * span, max(4., 3.5 * math.sqrt(depth)))
    curve = _response(stations, limits, reach)(base, min(.32, depth * .055))
    fade = np.minimum(1., np.minimum(stations, span - stations) / min(reach * .24, 2.))
    curve = np.clip(base + (curve - base) * fade, *limits)
    points = np.column_stack((stations, curve)) @ basis.T + origin
    points[[0, -1]] = [back[0], back[-1]]
    return LineString(points)

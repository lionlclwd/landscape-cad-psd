"""Design the lawn-facing edge once, retaining native circular arcs through CAD export."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import substring

OUTER_RULES = json.loads((Path(__file__).resolve().parents[2] / 'references/outer-shrub-line-rules.json').read_text('utf8'))
OUTER_STYLES = ('auto', *OUTER_RULES['profiles'])
OUTER_END_STYLES = ('auto', 'return', 'tangent', 'preserve')
OUTER_CURB_JOINS = ('auto', 'crisp', 'smooth')
CONTRAST = OUTER_RULES['groundcover_theory']['arc_contrast_rules']
LAWN = OUTER_RULES['lawn_edge']


def _option(raw, name, choices, aliases):
    if raw is None:
        return None
    text = str(raw).strip().lower()
    value = aliases.get(text, text)
    if value not in choices:
        raise ValueError(f'{name} 须为 {choices} 之一，收到：{raw!r}')
    return value


def parse_outer_style(raw):
    return _option(raw, 'outer_style', OUTER_STYLES, {
        'off': 'preserve', 'legacy': 'preserve', 'none': 'preserve', '保原形': 'preserve', '公园': 'park',
        'large_arc': 'large_lawn', '大弧': 'large_lawn', '大弧度': 'large_lawn', '大草地': 'large_lawn', '草地': 'large_lawn',
        '主路': 'major_road', '主干道': 'major_road', '道路': 'major_road', 'road': 'major_road',
        '自然': 'natural', 'free_curve': 'natural', '自由曲线': 'natural', '建筑': 'building_edge',
        '建筑旁': 'building_edge', 'building': 'building_edge', '园路': 'garden_path', '小区园路': 'garden_path',
        'path': 'garden_path', '节点': 'key_node', '重要节点': 'key_node', 'node': 'key_node', 'gateway': 'key_node',
        '住宅': 'residential', '规则线条': 'formal_linear', '线条式': 'formal_linear', 'linear': 'formal_linear',
        'formal': 'formal_linear', '规则块状': 'formal_block', '块状式': 'formal_block', 'block': 'formal_block',
    })


def parse_outer_end_style(raw):
    return _option(raw, 'outer_end_style', OUTER_END_STYLES, {
        'off': 'preserve', 'legacy': 'preserve', 'free': 'preserve', 'perp': 'return',
        'perpendicular': 'return', '回弧': 'return', '凸肩': 'return', '顺切': 'tangent',
    })


def parse_outer_curb_join(raw):
    return _option(raw, 'outer_curb_join', OUTER_CURB_JOINS, {
        'hard': 'crisp', '直交': 'crisp', '硬接': 'crisp', 'fillet': 'smooth', '倒圆': 'smooth', '顺滑': 'smooth',
    })


def resolve_outer_curve_config(style=None, *, scene=None, width_m=None, outer_band_width_m=None,
                               end_style=None, curb_join=None, min_convex_radius_m=None,
                               min_concave_radius_m=None, min_curb_angle_deg=None, fairing_strength=None):
    chosen = parse_outer_style(style) or parse_outer_style(scene) or 'preserve'
    if chosen == 'auto':
        chosen = parse_outer_style(scene) or 'auto'
    if chosen == 'auto':
        chosen = 'natural'
        if width_m is not None:
            chosen = 'large_lawn' if width_m >= 8.5 else 'garden_path' if width_m < 4.5 else 'natural'
    profile = dict(OUTER_RULES['profiles'][chosen], style=chosen)
    join = parse_outer_curb_join(curb_join)
    ending = parse_outer_end_style(end_style)
    fixed = chosen == 'preserve' or profile.get('preserve_straight_geometry')
    profile['curb_join'] = profile['default_curb_join'] if fixed or join in (None, 'auto') else join
    profile['end_style'] = profile['default_end_style'] if fixed or ending in (None, 'auto') else ending
    if not fixed and join == 'smooth' and ending in (None, 'auto'):
        profile['end_style'] = 'tangent'
    profile['outer_band_width_m'] = float(outer_band_width_m or 0)
    if fixed:
        return profile
    convex = max(profile['min_convex_radius_m'], profile['outer_band_width_m'] + 0.35)
    if width_m:
        convex = min(convex, max(0.55, width_m * 0.42))
    if min_convex_radius_m is not None:
        convex = float(min_convex_radius_m)
    profile['min_convex_radius_m'] = convex
    profile['min_concave_radius_m'] = max(profile['min_concave_radius_m'], convex * profile['concave_to_convex_ratio'])
    if min_concave_radius_m is not None:
        profile['min_concave_radius_m'] = float(min_concave_radius_m)
    if min_curb_angle_deg is not None:
        profile['min_curb_angle_deg'] = float(min_curb_angle_deg)
    if fairing_strength is not None:
        profile['fairing_strength'] = float(fairing_strength)
    if not 0 <= profile['fairing_strength'] <= 1 or not 0 <= profile['min_curb_angle_deg'] <= 90:
        raise ValueError('外圈光顺强度或交角超限')
    if not all(0 < radius < math.inf for radius in (convex, profile['min_concave_radius_m'])):
        raise ValueError('自然式外圈凸、凹最小半径须为正数')
    return profile


def _complex(points):
    return np.asarray(points, dtype=float)[..., :2] @ np.array([1, 1j])


def _xy(values):
    return np.stack((values.real, values.imag), axis=-1)


def _vertex(point, bulge=0.):
    return float(point.real), float(point.imag), float(bulge)


def _arcs(vertices):
    starts = _complex(vertices)
    chords = np.roll(starts, -1) - starts
    bulges = np.asarray(vertices)[:, 2]
    angles = 4 * np.arctan(bulges)
    lengths = abs(chords) / np.sinc(angles / math.tau)
    return starts, np.angle(chords) - angles / 2, angles, lengths


def _move(heading, turn, length):
    return length * np.sinc(turn / math.tau) * np.exp(1j * (heading + turn / 2))


def lawn_controls(outer, profile, domain=None):
    raw = outer.get('lawn', {})
    if not isinstance(raw, dict) or set(raw) - {'tension', 'shoulder', 'bay', 'hold_m', 'spaces', 'depth_m'}:
        raise ValueError('outer.lawn 仅接受 tension、shoulder、bay、hold_m、spaces、depth_m')
    spaces = []
    if 'spaces' in raw:
        from lawn_space import parse_spaces
        spaces = parse_spaces(raw['spaces'], domain)
    elif 'depth_m' in raw:
        raise ValueError('depth_m 仅用于指定 spaces 的直边')
    tension = raw.get('tension', LAWN['default_tension'])
    hold = raw.get('hold_m', LAWN['default_hold_m'])
    if type(tension) not in (int, float) or not 0 <= tension <= 1:
        raise ValueError('草坪曲线 tension 须为 0 到 1 的数')
    if type(hold) not in (int, float) or not 0 < hold < math.inf:
        raise ValueError('肩湾控制容差 hold_m 须为正数')
    marks = []
    for role in ('shoulder', 'bay'):
        if role not in raw:
            continue
        index = raw[role]
        if type(index) is not int or not 0 <= index < len(outer.get('free', [])):
            raise ValueError(f'{role} 须为 free 的有效下标，从 0 起算')
        marks.append((role, index, tuple(map(float, outer['free'][index]))))
    if len(marks) == 2 and math.dist(marks[0][2], marks[1][2]) <= 2 * hold:
        raise ValueError('主肩与深湾的控制范围重叠，请拉开控制点')
    if 'hold_m' in raw and not marks:
        raise ValueError('指定 hold_m 时需选择主肩或深湾')
    return dict(tension=tension, hold_m=hold, marks=marks, reach=profile['min_inflection_span_m'] / 2, spaces=spaces)


def _foot_on_front(target, starts, headings, turns, lengths):
    """Closest point on bounded arcs, including the straight limit, for each solver trial."""
    local = (target - starts) * np.exp(-1j * headings)
    angle = np.angle(1 + 1j * local * turns / lengths)
    fraction = np.divide(angle, turns, out=local.real / lengths, where=abs(turns) > 1e-9)
    nearer_end = abs(local - _move(0., turns, lengths)) < abs(local)
    fraction = np.where((fraction >= 0) & (fraction <= 1), fraction, nearer_end)
    points = starts + _move(headings, turns * fraction, lengths * fraction)
    indices = np.argmin(abs(points - target), axis=-1, keepdims=True)
    foot, sweep, progress = (np.take_along_axis(values, indices, axis=-1)[..., 0]
                             for values in (points, turns, fraction))
    return foot, sweep, progress, indices[..., 0]


def _held_marks(controls, starts, headings, turns, lengths, orientation=1):
    report = {}
    for role, index, coords in controls['marks']:
        target = complex(*coords)
        point, sweep, fraction, owner = _foot_on_front(target, starts, headings, turns, lengths)
        sign = orientation if role == 'shoulder' else -orientation
        stations = np.r_[0., np.cumsum(lengths)]
        center = stations[owner] + fraction * lengths[owner]
        probes = center + np.array([-controls['reach'], 0., controls['reach']])
        bend = sign * np.diff(np.interp(probes, stations, np.r_[0., np.cumsum(turns)]))
        if (sign * sweep <= 1e-7 or abs(point - target) > controls['hold_m'] or
                min(bend) <= 0 or sum(bend) < math.radians(2)):
            return None
        report[role] = dict(free_index=index, xy_m=list(_vertex(point)[:2]),
                            error_m=round(float(abs(point - target)), 5), turn_deg=round(math.degrees(sum(bend)), 2))
    return report


def _lawn_rhythm(turns, lengths):
    """Measure an open grass edge by uninterrupted directions of turn, not pin splits."""
    jumps = abs(np.diff(turns / lengths))
    active = abs(turns) > 1e-9
    curved = turns[active]
    starts = np.r_[0, np.flatnonzero(np.diff(np.sign(curved))) + 1]
    spans = np.add.reduceat(lengths[active], starts) if len(curved) else np.array([])
    sweeps = np.add.reduceat(curved, starts) if len(curved) else np.array([])
    repeated = any(_contrast(spans[index:index + 3]) < LAWN['repeat_length_ratio'] and
                   _contrast(abs(sweeps[index:index + 3])) < LAWN['repeat_turn_ratio']
                   for index in range(len(spans) - 2))
    return dict(max_curvature_jump_per_m=round(float(jumps.max(initial=0.)), 6),
                curvature_variation_per_m=round(float(jumps.sum()), 6),
                stroke_lengths_m=spans.round(3).tolist(), stroke_turns_deg=np.degrees(sweeps).round(2).tolist(),
                repeated_strokes=repeated)


def _axis_parameters(spec):
    if not isinstance(spec, dict) or set(spec) - {'points_m', 'width_m', 'min_stagger_m'}:
        raise ValueError('lawn_axis 仅接受 points_m、width_m、min_stagger_m')
    points = np.asarray(spec.get('points_m'), dtype=float)
    width = spec.get('width_m')
    stagger = spec.get('min_stagger_m', 0.)
    if points.shape != (2, 2) or not np.isfinite(points).all() or math.dist(*points) < .001:
        raise ValueError('草坪轴线需要两个不同的米制平面点')
    if (type(width) not in (float, int) or not 0 < width < math.inf or
            type(stagger) not in (float, int) or not 0 <= stagger < math.inf):
        raise ValueError('草坪轴线 width_m 须为正数，min_stagger_m 须为非负数')
    return points, width, stagger


def axis_space(spec):
    points, width, _ = _axis_parameters(spec)
    strip = LineString(points).buffer(width / 2, cap_style='flat')
    return dict(id='lawn_axis', role='lawn', geometry=shapely.geometry.mapping(strip))


def audit_lawn_axis(spec, domain, groups):
    """Test the full grass strip between two sections, not just isolated width samples."""
    points, width, stagger = _axis_parameters(spec)
    axis = LineString(points)
    origin, end = _complex(points)
    heading = (end - origin) / axis.length
    shoulders, beds = [], []
    for group in groups:
        audit = group['outer_curve_audit']
        if not group['native_levels'][0] or 'status' not in audit:
            raise ValueError('草坪轴线复核需要各组已核验的原生 CAD 母线')
        beds.append(group['shrub'])
        shoulder = audit.get('lawn', {}).get('controls', {}).get('shoulder')
        if shoulder:
            shoulders.append(shoulder['xy_m'])
    opening = domain.difference(shapely.union_all(beds))
    midpoint = axis.interpolate(.5, normalized=True)
    patch = next((part for part in shapely.get_parts(opening) if part.covers(midpoint)), None)
    if patch is None:
        raise ValueError('草坪轴线被地被、场界或保护面切断')
    basis = np.array([[heading.real, -heading.imag], [heading.imag, heading.real]])
    local_patch = shapely.transform(patch, lambda coords: (coords - points[0]) @ basis)
    reach = math.dist(patch.bounds[:2], patch.bounds[2:]) + 1.
    slab = shapely.box(0., -reach, axis.length, reach)
    outside = shapely.difference(slab, local_patch, grid_size=1e-8)
    spine = LineString([(0., 0.), (axis.length, 0.)])
    if spine.intersects(outside):
        raise ValueError('草坪轴线被地被、场界或保护面切断')
    clearance = 2 * (spine.distance(outside) - .00025)
    if clearance < width:
        raise ValueError(f'草坪轴线连续净宽不足：{max(clearance, 0.):.3f} m，要求 {width:g} m')
    left, right = [], []
    margin = patch.buffer(.00026)
    for coords in shoulders:
        local = (complex(*coords) - origin) / heading
        if not -1e-8 <= local.real <= axis.length + 1e-8:
            continue
        foot = origin + heading * local.real
        cross = LineString([(foot.real, foot.imag), coords])
        if patch.boundary.distance(Point(coords)) <= .00026 and margin.covers(cross):
            (left if local.imag > 0 else right).append(float(local.real))
    separation = min((abs(first - second) for first in left for second in right), default=None)
    if stagger and separation is None:
        raise ValueError('无法核验错峰：请在同一片草坪的轴段两侧分别指定可直接投到该段的主肩')
    if stagger and separation < stagger:
        raise ValueError(f'相对主肩错峰距离不足：{separation:.3f} m，要求 {stagger:g} m')
    return dict(axis_width_m=width, clear_width_m=round(float(clearance), 4),
                open_patch_m2=round(float(patch.area), 3),
                shoulder_stagger_m=round(separation, 4) if separation is not None else None)


def sample_ring(vertices, tolerance=.00025):
    """Polygonal calculation copy only. Never fit delivery curves back to this copy."""
    starts, headings, turns, lengths = _arcs(vertices)
    steps = np.maximum(1, np.ceil(np.sqrt(lengths * abs(turns) / (8 * tolerance))))
    if not np.isfinite(steps).all() or steps.sum() > 2000000:
        raise ValueError('圆弧采样超限，请检查米制单位、弓高和容差')
    steps = steps.astype(int)
    indices = np.repeat(np.arange(len(steps)), steps)
    fractions = (np.arange(len(indices)) - (np.cumsum(steps) - steps)[indices]) / steps[indices]
    points = starts[indices] + _move(headings[indices], turns[indices] * fractions, lengths[indices] * fractions)
    return _xy(points)


def _classify_ring_runs(ring, domain_boundary, eps_enter):
    """Lock contiguous contacts, not isolated points near a construction line."""
    coords = np.asarray(ring.coords[:-1])
    following = np.roll(coords, -1, axis=0)
    distances = shapely.distance(shapely.points(coords), domain_boundary)
    mids = shapely.distance(shapely.points((coords + following) / 2), domain_boundary)
    errors = np.maximum.reduce([distances, np.roll(distances, -1), mids])
    locked = errors <= eps_enter
    loose = errors <= max(.065, 3 * eps_enter)
    while True:
        expand = loose & ~locked & (np.roll(locked, 1) | np.roll(locked, -1))
        if not expand.any():
            break
        locked |= expand
    changes = np.flatnonzero(locked != np.roll(locked, 1))
    if not len(changes):
        return [('hard', np.asarray(ring.coords))] if locked.all() else [('free', coords)]
    for first, last in zip(changes, np.r_[changes[1:], changes[0] + len(coords)]):
        indices = np.arange(first, last) % len(coords)
        if not locked[first] and errors[indices].max() <= .02:
            if np.linalg.norm(following[indices] - coords[indices], axis=1).sum() < .6:
                locked[indices] = True
    if locked.all():
        return [('hard', np.asarray(ring.coords))]
    changes = np.flatnonzero(locked != np.roll(locked, 1))
    runs = []
    for first, last in zip(changes, np.r_[changes[1:], changes[0] + len(coords)]):
        points = coords[np.arange(first, last + 1) % len(coords)]
        if locked[first]:
            line = LineString(points).simplify(1e-8)
            points = _survey_path(line, domain_boundary)
        runs.append(('hard' if locked[first] else 'free', points))
    return runs


def _survey_path(line, boundary):
    """Recover original bearings and real short corners, including across a ring seam."""
    start, end = Point(line.coords[0]), Point(line.coords[-1])
    best = None
    for path in shapely.get_parts(shapely.line_merge(boundary)):
        if max(path.distance(start), path.distance(end)) > .066:
            continue
        low, high = sorted([path.project(start), path.project(end)])
        if high - low < 1e-8:
            continue
        options = [substring(path, low, high)]
        if path.is_ring and path.length - high + low > 1e-8:
            options.append(LineString([*substring(path, high, path.length).coords, *substring(path, 0, low).coords[1:]]))
        for option in options:
            if abs(option.length - line.length) > .3:
                continue
            gap = option.hausdorff_distance(line)
            if gap <= .066 and (best is None or gap < best[0]):
                points = np.asarray(option.simplify(1e-8).coords)
                if start.distance(Point(points[-1])) < start.distance(Point(points[0])):
                    points = points[::-1]
                best = gap, points
    return best[1] if best else np.asarray(line.coords)


def _landing(front, back, first, profile, drift):
    """Use an inward shoulder or a true forward tangent, never a reversed tangent cusp."""
    front = front if first else front[::-1]
    back = back[::-1] if first else back
    direction = (back[1] - back[0]) / abs(back[1] - back[0])
    stations = np.r_[0., np.cumsum(abs(np.diff(front)))]
    radius = profile['min_convex_radius_m']
    near = min(stations[-1] * .25, max(1.5, radius * 1.45))
    approach = np.interp(near, stations, front) - front[0]
    angle = abs(np.angle(approach / direction))
    ending = profile['end_style']
    if ending == 'preserve':
        return 0., np.angle((front[1] - front[0]) * (1 if first else -1))
    tangent = ending == 'tangent' or (ending == 'auto' and (profile['curb_join'] == 'smooth' or angle > 2.35))
    target = math.pi if tangent else math.radians(profile['target_return_angle_deg'])
    trim = radius * max(0., (1. - math.cos(max(0., target - angle))) / max(.15, math.sin(angle)))
    trim = min(trim, drift * .94, max(0., abs(back[1] - back[0]) - .6), abs(back[1] - back[0]) * .43)
    heading = np.angle(direction) + (-target if first else target - math.pi)
    return trim, heading


def _contrast(values):
    values = np.sort(values, axis=-1)
    count = values.shape[-1]
    if count < 2:
        return np.ones(values.shape[:-1])
    offset = .1 * (count - 1) if count >= 6 else 0.
    index = int(offset)
    weight = offset - index
    small = values[..., index] * (1 - weight) + values[..., index + 1] * weight
    large = values[..., -1-index] * (1 - weight) + values[..., -2-index] * weight
    return large / np.maximum(small, 1e-10)


def _macro_knots(samples, count, profile, closed, headings):
    """Smooth the unwrapped bearing over a physical distance, not a vertex count."""
    chords = np.diff(samples)
    length = abs(chords).sum()
    bearings = np.unwrap(np.angle(chords))
    half = max(1, round(.36 * profile['min_inflection_span_m'] * len(chords) / length))
    half = min(half, len(chords) // 4)
    if closed:
        padded = np.r_[bearings[-half:] - math.tau, bearings, bearings[:half] + math.tau]
    else:
        padded = np.pad(bearings, half, mode='edge')
    smooth = np.convolve(padded, np.ones(2 * half) / (2 * half), mode='valid')
    if closed:
        smooth[-1] = smooth[0] + math.tau
    else:
        smooth[[0, -1]] += np.angle(np.exp(1j * (headings - smooth[[0, -1]])))
    weights = 1 / len(chords) + .58 * abs(np.diff(smooth)) / max(1., abs(np.diff(smooth)).sum())
    params = np.r_[0., np.cumsum(weights)]
    position = np.linspace(0., length, len(samples))
    knots = np.interp(np.linspace(0, params[-1], count + 1), params, position)
    return np.interp(knots, position, smooth), np.diff(knots)


def _phases(turns, lengths, profile, closed):
    """Least lost turning angle subject to a physical minimum bay length and a reversal budget."""
    size = len(turns)
    budget = max(0, int(lengths.sum() * profile['target_inflections_per_10m_max'] / 10))
    signs = np.sign(turns)
    spans = np.r_[0, np.flatnonzero(np.diff(signs)) + 1, size]
    valid_ends = not profile.get('lawn') or profile['end_style'] == 'preserve' or min(signs[0], signs[-1]) > 0
    if valid_ends and len(spans) - 2 + int(closed and signs[0] != signs[-1]) <= budget:
        widths = np.add.reduceat(lengths, spans[:-1])
        if np.all(widths[1:-1] >= profile['min_inflection_span_m']):
            return signs
    states = {(0, 0, 1): (0., [])}
    if closed or profile['end_style'] == 'preserve':
        states[0, 0, -1] = (0., [])
    for first in range(size):
        for (index, flips, sign), (cost, sequence) in list(states.items()):
            if index != first:
                continue
            for last in range(first + 1, size + 1):
                if last < size and flips >= budget:
                    continue
                if first and last < size and lengths[first:last].sum() < profile['min_inflection_span_m']:
                    continue
                if last == size:
                    if not closed and profile['end_style'] != 'preserve' and sign < 0:
                        continue
                    if closed and sequence and sign != sequence[0] and flips >= budget:
                        continue
                key = (last, flips + 1, -sign)
                score = cost + np.maximum(-sign * turns[first:last], 0.).sum()
                if key not in states or score < states[key][0]:
                    states[key] = score, sequence + [sign] * (last - first)
    return np.asarray(min(value for key, value in states.items() if key[0] == size)[1])


def _space_contacts(points, spaces, drift):
    """Keep the near side of each ground mass, not its centre or every survey vertex."""
    guide = LineString(_xy(points - points[0]))
    corridor = guide.buffer(drift + .1, cap_style='flat')
    contacts = []
    for _, role, patch in spaces:
        local = shapely.transform(patch, lambda coords: coords - _xy(points[0]))
        for part in shapely.get_parts(local.intersection(corridor)):
            if part.is_empty:
                continue
            point = shapely.shortest_line(guide, part).coords[-1]
            contacts.append((complex(*point), 1 if role == 'bed' else -1))
    if contacts:
        targets, sides = zip(*contacts)
        return np.array(targets), np.array(sides)


def _fit_arcs(samples, count, profile, headings, closed, contacts=None):
    """Solve for shared tangent angles and span lengths. Closure is a linear length constraint."""
    lawn = profile.get('lawn')
    origin = samples[0]
    samples = samples - samples[0]
    initial, spans = _macro_knots(samples, count, profile, closed, headings)
    length = spans.sum()
    stations = np.linspace(0., length, len(samples))
    lower = min(profile['min_arc_length_m'] + .025, .85 * length / count)
    radius = profile['min_convex_radius_m']
    ratio = profile['concave_to_convex_ratio']
    params = np.r_[initial[0 if closed else 1:-1], spans]
    fractions = np.arange(6) / 6
    phases = None

    def unpack(batch):
        internal = batch[:, :-count]
        if closed:
            angles = np.column_stack((internal, internal[:, 0] + math.tau))
        else:
            angles = np.pad(internal, ((0, 0), (1, 1)))
            angles[:, [0, -1]] = initial[[0, -1]]
        turns = np.diff(angles, axis=1)
        lengths = batch[:, -count:]
        directions = _move(angles[:, :-1], turns, 1.)
        axes = _xy(directions)
        error = _xy(samples[-1] - (directions * lengths).sum(axis=1))
        adjust = np.linalg.solve(axes.transpose(0, 2, 1) @ axes + 1e-12 * np.eye(2), error[..., None])
        lengths = lengths + (axes @ adjust)[..., 0]
        return angles[:, :-1], turns, lengths, directions * lengths

    def residual(batch):
        bearings, turns, lengths, chords = unpack(batch)
        starts = np.cumsum(chords, axis=1) - chords
        chain = starts[..., None] + _move(bearings[..., None], turns[..., None] * fractions,
                                        lengths[..., None] * fractions)
        distances = np.cumsum(lengths, axis=1) - lengths
        marks = distances[..., None] + lengths[..., None] * fractions
        reference = np.interp(marks * length / np.maximum(1., lengths.sum(axis=1))[:, None, None], stations, samples)
        deviation = (chain - reference).reshape(len(batch), -1)
        safe_lengths = np.maximum(lengths, .01)
        curvature = turns / safe_lengths
        convex = np.maximum(1e-5, curvature.max(axis=1, keepdims=True))
        concave = np.minimum(.995 / profile['min_concave_radius_m'], convex / (ratio + .012))
        penalties = [deviation.real, deviation.imag, 12 * np.minimum(lengths - lower, 0),
                     15 * np.maximum(abs(turns) - math.pi, 0),
                     40 * np.maximum(radius * curvature - .993, 0),
                     120 * np.minimum(curvature + concave, 0),
                     .065 * (lengths - spans), .15 * np.diff(curvature, axis=1)]
        if lawn:
            span = profile['min_inflection_span_m']
            weight = lawn['tension'] * span ** 2
            spacing = (safe_lengths[:, :-1] + safe_lengths[:, 1:]) / (2 * span)
            penalties.extend([.44 * weight * np.diff(curvature, axis=1) / np.sqrt(spacing),
                              .16 * weight * curvature * np.sqrt(safe_lengths / span)])
            if contacts is not None:
                targets, sides = contacts
                foot, sweep, fraction, owner = _foot_on_front(
                    targets[:, None], starts[:, None], bearings[:, None], turns[:, None], safe_lengths[:, None])
                tangent = np.take_along_axis(bearings, owner, axis=1) + sweep * fraction
                clearance = sides * ((targets - foot) * np.exp(-1j * tangent)).imag
                penalties.append(18 * np.minimum(clearance - .06, 0.))
            for role, _, coords in lawn['marks']:
                target = complex(*coords) - origin
                foot, sweep, _, _ = _foot_on_front(target, starts, bearings, turns, safe_lengths)
                error = foot - target
                direction = 1 if role == 'shoulder' else -1
                pull = min(200., max(12., 1. / lawn['hold_m']))
                penalties.extend([pull * error.real, pull * error.imag, 8 * np.minimum(direction * sweep - .04, 0.)])
        if phases is not None:
            penalties.append(55 * np.minimum(phases * turns - .035, 0))
        if not closed and profile['end_style'] != 'preserve':
            penalties.append(20 * np.minimum(turns[:, [0, -1]] - .025, 0))
        if profile.get('require_arc_contrast') and count >= CONTRAST['min_free_arcs_for_check']:
            radii = np.minimum(CONTRAST['max_radius_cap_for_contrast_m'], 1 / np.maximum(abs(curvature), 1e-9))
            for values, key in ((radii, 'min_radius_contrast_ratio'), (safe_lengths, 'min_length_contrast_ratio')):
                penalties.append(6 * np.minimum(_contrast(values)[:, None] - CONTRAST[key] - .01, 0.))
        return np.column_stack(penalties)

    step = 1e-5
    probes = np.vstack([np.zeros(len(params)), step * np.eye(len(params))])
    for stage in range(2):
        damping = .01
        for _ in range(30):
            batch = residual(params + probes)
            base = batch[0]
            jacobian = (batch[1:] - base) / step
            normal = jacobian @ jacobian.T
            delta = np.linalg.solve(normal + damping * np.diag(normal.diagonal() + .01), jacobian @ base)
            candidate = residual((params - delta)[None, :])[0]
            gain = float(base @ base - candidate @ candidate)
            if gain > 0:
                params -= delta
                damping = max(.00001, damping * .45)
                if gain < 1e-7:
                    break
            else:
                damping *= 5
                if damping > 1e6:
                    break
        bearings, turns, lengths, chords = (value[0] for value in unpack(params[None, :]))
        if stage == 0 and np.all(lengths > 0):
            phases = _phases(turns, lengths, profile, closed)
            if np.all(phases * turns > 0):
                break
    if lengths.min() <= 0 or abs(chords.sum() - samples[-1]) > 1e-7 or abs(turns).max() > math.pi + .01:
        return None
    return np.r_[0j, np.cumsum(chords)[:-1]], turns, lengths


def _design_front(points, profile, drift, headings=None, accept=None):
    closed = headings is None
    distances = np.r_[0., np.cumsum(abs(np.diff(points)))]
    length = distances[-1]
    if length < .4:
        return None
    stations = np.linspace(0., length, min(801, max(65, math.ceil(length / .16) + 1)))
    samples = np.interp(stations, distances, points)
    density_min, density_max = profile['target_arcs_per_10m']
    first = max(3 if closed else 2, math.ceil(length * density_min / 10))
    first = min(first, 28)
    last = max(first, min(28, math.ceil(length * density_max / 10)))
    best = None
    lawn = profile.get('lawn')
    contacts = _space_contacts(points, lawn['spaces'], drift) if lawn and lawn.get('spaces') else None
    for count in range(first, last + 1):
        fit = _fit_arcs(samples, count, profile, headings, closed, contacts)
        if fit is None:
            continue
        starts, turns, lengths = fit
        positions = np.r_[starts + points[0], points[-1]]
        bearings = np.angle(np.diff(positions)) - turns / 2
        fractions = np.linspace(0., 1., 18, endpoint=False)
        curve = positions[:-1, None] + _move(bearings[:, None], turns[:, None] * fractions, lengths[:, None] * fractions)
        trace = LineString(_xy(np.r_[curve.ravel(), points[-1]]))
        if not trace.is_simple:
            continue
        deviation = LineString(_xy(points)).hausdorff_distance(trace)
        if deviation > drift:
            continue
        signs = np.sign(turns[abs(turns) > 1e-7])
        flips = np.count_nonzero(np.diff(np.r_[signs, signs[:1]] if closed else signs))
        per_ten = 10 / lengths.sum()
        excess = max(0., flips * per_ten - profile['target_inflections_per_10m_max'])
        excess += max(0., count * per_ten - density_max, density_min - count * per_ten)
        excess += max(0., profile['min_arc_length_m'] - lengths.min())
        radii = lengths / np.maximum(abs(turns), 1e-10)
        excess += max(0., profile['min_convex_radius_m'] - radii[turns > 0].min(initial=np.inf))
        excess += max(0., profile['min_concave_radius_m'] - radii[turns < 0].min(initial=np.inf))
        if np.any(turns < 0) and np.any(turns > 0):
            ratio = radii[turns < 0].min() / radii[turns > 0].min()
            excess += max(0., profile['concave_to_convex_ratio'] - ratio)
        if count >= CONTRAST['min_free_arcs_for_check'] and flips >= 2:
            capped = np.minimum(radii, CONTRAST['max_radius_cap_for_contrast_m'])
            excess += max(0., CONTRAST['min_radius_contrast_ratio'] - _contrast(capped))
            excess += max(0., CONTRAST['min_length_contrast_ratio'] - _contrast(lengths))
        score = deviation + count * profile['bake_arc_tol_m'] * (profile['fairing_strength'] + .5) + 4 * excess
        repeated = False
        if lawn:
            if profile['end_style'] != 'preserve' and min(turns[0], turns[-1]) < 0:
                continue
            if _held_marks(lawn, positions[:-1], bearings, turns, lengths) is None:
                continue
            rhythm = _lawn_rhythm(turns, lengths)
            repeated = rhythm['repeated_strokes']
            jumps = rhythm['max_curvature_jump_per_m'] + .25 * rhythm['curvature_variation_per_m']
            score += lawn['tension'] * (.1 * profile['min_inflection_span_m'] ** 2 * jumps + .12 * flips)
        rank = (excess > 0., repeated, score)
        if best is None or rank < best[0]:
            vertices = [_vertex(point, math.tan(turn / 4)) for point, turn in zip(positions, turns)]
            if accept is not None and not accept(vertices):
                continue
            best = rank, vertices
        if not lawn and not excess and deviation < profile['bake_arc_tol_m'] * 2:
            break
    return best[1] if best else None


def design_polygon(poly, domain, profile, tolerance=.003, wall_edges=None):
    """Return a validated calculation polygon and its original XYB design, or decline the edit."""
    boundary = domain.boundary
    if wall_edges is not None and not wall_edges.is_empty:
        extra = wall_edges.intersection(poly.exterior).difference(boundary.buffer(1e-7))
        if extra.length > 0:
            boundary = boundary.union(extra)
    width = 2 * shapely.maximum_inscribed_circle(poly, tolerance=.05).length
    if width < .8 or profile['style'] == 'preserve' or profile.get('preserve_straight_geometry'):
        return None
    drift = min(profile['max_drift_cap_m'], max(.35, width * profile['max_drift_ratio']))
    runs = _classify_ring_runs(orient(poly).exterior, boundary, min(tolerance, .001))
    chains = {}
    hard = {idx: _complex(coords) for idx, (kind, coords) in enumerate(runs) if kind == 'hard'}
    lawn = profile.get('lawn')
    if lawn and (len(runs) != 2 or len(hard) != 1):
        return None
    precision = min(tolerance * .15, .00025)
    allowed = domain.buffer(1e-8)

    def valid(candidate):
        return (candidate.is_valid and candidate.area > 0 and allowed.covers(candidate) and
                candidate.exterior.hausdorff_distance(poly.exterior) <= drift and
                all(candidate.covers(patch) if role == 'bed' else candidate.relate_pattern(patch, 'F********')
                    for _, role, patch in (lawn or {}).get('spaces', [])))

    if not hard:
        points = _complex(runs[0][1])
        chains[0] = _design_front(np.r_[points, points[0]], profile, drift)
    else:
        for idx, (kind, coords) in enumerate(runs):
            if kind != 'free':
                continue
            before = hard[(idx - 1) % len(runs)]
            after = hard[(idx + 1) % len(runs)]
            points = _complex(coords)
            trim_start, start = _landing(points, before, True, profile, drift)
            trim_end, end = _landing(points, after, False, profile, drift)
            if lawn and (lawn['marks'] or lawn.get('spaces')):
                trim_start = trim_end = 0.
            before[-1] += trim_start * (before[-2] - before[-1]) / abs(before[-2] - before[-1])
            after[0] += trim_end * (after[1] - after[0]) / abs(after[1] - after[0])
            distances = np.r_[0., np.cumsum(abs(np.diff(points)))]
            inside = (distances > trim_start) & (distances < distances[-1] - trim_end)
            guide = np.r_[before[-1], points[inside], after[0]]
            accept = None
            if lawn:
                back = [_vertex(point) for point in after[:-1]]

                def accept(front):
                    return valid(Polygon(sample_ring(front + back, precision)))

            chains[idx] = _design_front(guide, profile, drift, np.array([start, end]), accept)
        for idx, points in hard.items():
            chains[idx] = [_vertex(point) for point in points[:-1]]
    if not all(chains.values()):
        return None
    vertices = [vertex for idx in range(len(runs)) for vertex in chains[idx]]
    if len(vertices) < 3:
        return None
    candidate = Polygon(sample_ring(vertices, precision), poly.interiors)
    if not valid(candidate):
        return None
    return candidate, vertices, [LineString(_xy(points)) for points in hard.values()]


def split_at_pins(vertices, pins, tolerance, *, closed=True):
    """Split at exact angular stations. Return the same CAD points for the transverse arcs."""
    if not pins:
        return vertices, {}
    starts, bearings, turns, lengths = _arcs(vertices)
    straight = abs(turns) < 1e-10
    radii = lengths / np.where(straight, 1, turns)
    cuts = [[] for _ in vertices]
    snapped = {}
    for pin in pins:
        point = complex(*pin)
        local = (point - starts) * np.exp(-1j * bearings)
        along = np.angle(1 + 1j * local / radii)
        along = np.where(along * turns < 0, along + np.sign(turns) * math.tau, along)
        fraction = np.where(straight, local.real / lengths, along / np.where(straight, 1., turns))
        projected = starts + _move(bearings, turns * fraction, lengths * fraction)
        inside = (fraction > 0.) & (fraction < 1.)
        if not closed:
            inside[-1] = False
        distance = np.where(inside, abs(projected - point), np.inf)
        index = int(np.argmin(distance))
        closest = int(np.argmin(abs(starts - point)))
        if abs(starts[closest] - point) <= tolerance:
            snapped[pin] = vertices[closest][:2]
        elif distance[index] <= tolerance:
            cuts[index].append((float(fraction[index]), pin))
        else:
            raise ValueError('分种端点未落在对应的 CAD 圈线上')
    result = []
    for index, stops in enumerate(cuts):
        previous = 0.
        origin = vertices[index][:2]
        for fraction, pin in sorted(stops):
            if fraction - previous > 1e-9:
                result.append((*origin, math.tan(turns[index] * (fraction - previous) / 4)))
                origin = _vertex(starts[index] + _move(bearings[index], turns[index] * fraction, lengths[index] * fraction))[:2]
                previous = fraction
            snapped[pin] = origin
        result.append((*origin, math.tan(turns[index] * (1 - previous) / 4)))
    return result, snapped


def _offset_features(vertices, offset):
    starts, bearings, turns, lengths = _arcs(vertices)
    if not shapely.is_ccw(shapely.LinearRing(sample_ring(vertices))):
        reversed_ring = [_vertex(starts[index], -vertices[index - 1][2]) for index in reversed(range(len(starts)))]
        starts, bearings, turns, lengths = _arcs(reversed_ring)
    normals = 1j * np.exp(1j * bearings)
    incoming = np.roll(normals * np.exp(1j * turns), 1)
    corners = np.angle(normals / incoming)
    features = []
    for index, origin in enumerate(starts):
        if corners[index] < -1e-6:
            features.append((origin, incoming[index], corners[index], 0., 0.))
        radius = lengths[index] / turns[index] if abs(turns[index]) > 1e-10 else math.inf
        if not 0 < radius <= offset:
            features.append((origin, normals[index], turns[index], radius, lengths[index]))
    return features


def _offset_join(left, right, center, offset):
    origin, normal, turn, radius, length = left
    end_normal = normal * np.exp(1j * turn)
    end = origin + _move(np.angle(normal) - math.pi / 2, turn, length)
    if abs(end - right[0]) < 1e-7 and abs(end_normal - right[1]) < 1e-6:
        return end + offset * end_normal, end_normal, end_normal
    for _ in range(12):
        directions, errors = [], []
        for origin, normal, turn, radius, length in (left, right):
            if math.isinf(radius):
                directions.append(normal)
                errors.append((normal.conjugate() * (center - origin)).real - offset)
            else:
                radial = (origin - center + radius * normal) / (radius - offset)
                if abs(radial) < 1e-9:
                    return None
                directions.append(radial / abs(radial))
                errors.append((1 - abs(radial)) * (radius - offset))
        if max(map(abs, errors)) < 1e-8:
            return center, *directions
        matrix = _xy(np.asarray(directions))
        if abs(np.linalg.det(matrix)) < 1e-7:
            return None
        center -= complex(*np.linalg.solve(matrix, errors))
    return None


def _offset_part(features, guide, distance, fillet, tolerance):
    """The eroded ring selects surviving spans; intersections use their exact lines and circles."""
    offset = distance + fillet
    rim = orient(guide).exterior
    count = min(12000, max(80, math.ceil(rim.length / .025)))
    points = _complex(shapely.get_coordinates(shapely.line_interpolate_point(rim, np.arange(count) * rim.length / count)))
    nearest = np.full(count, np.inf)
    owners = np.full(count, -1)
    for index, (origin, normal, turn, radius, length) in enumerate(features):
        local = (points - origin) / normal
        if math.isinf(radius):
            error = abs(local.real - offset)
            outside = np.maximum(local.imag, -local.imag - length)
        else:
            radial = (radius - local) / (radius - offset)
            error = abs(abs(radius - local) - abs(radius - offset))
            angle = np.angle(radial * np.exp(-.5j * turn))
            outside = (abs(angle) - .5 * abs(turn)) * abs(radius - offset)
        gap = np.hypot(error, np.maximum(outside, 0.))
        owners[gap < nearest] = index
        nearest = np.minimum(nearest, gap)
    changes = np.flatnonzero(owners != np.roll(owners, 1))
    if len(changes) < 2:
        return None
    active = [features[owners[index]] for index in changes]
    joins = [_offset_join(active[index - 1], active[index], points[station], offset)
             for index, station in enumerate(changes)]
    if not all(joins):
        return None
    result = []
    for index, (center, incoming, outgoing) in enumerate(joins):
        corner = np.angle(outgoing / incoming)
        if corner < -1e-5 or corner >= math.pi - 1e-4:
            return None
        if fillet and corner > 1e-7:
            result.append(_vertex(center - fillet * incoming, math.tan(corner / 4)))
        next_center, next_incoming, _ = joins[(index + 1) % len(joins)]
        start = center - fillet * outgoing
        chord = next_center - fillet * next_incoming - start
        if abs(chord) < .005:
            return None
        sweep = 2 * np.angle(chord / (-1j * outgoing))
        if abs(sweep) > math.tau - .01 or abs(outgoing * np.exp(1j * sweep) - next_incoming) > 1e-5:
            return None
        result.append(_vertex(start, math.tan(sweep / 4) if abs(sweep) > 1e-8 else 0.))
    polygon = Polygon(sample_ring(result, min(.00025, tolerance * .15)))
    if not polygon.is_valid or polygon.exterior.hausdorff_distance(guide.buffer(fillet, quad_segs=48).exterior) > .01:
        return None
    return polygon, result


def native_inset(vertices, distance, fillet, parent, tolerance):
    if len(vertices) > 200 or parent.interiors:
        return None
    guide = parent.buffer(-distance - fillet, quad_segs=48)
    if guide.is_empty:
        return []
    features = _offset_features(vertices, distance + fillet)
    parts = []
    for poly in shapely.get_parts(guide):
        part = _offset_part(features, poly, distance, fillet, tolerance)
        if not part or not parent.contains(part[0]) or parent.boundary.distance(part[0].boundary) < distance - tolerance:
            return None
        parts.append(part)
    return parts if shapely.MultiPolygon([part[0] for part in parts]).is_valid else None


def audit_outer_ring_vertices(vertices_xyb, *, wall_corners=(), hard_corners=(), domain_boundary=None,
                              hard_edges=None, profile=None):
    """Measure actual arc geometry; do not count wall turns as reversals of the lawn edge."""
    if len(vertices_xyb) < 2:
        raise ValueError('外圈至少需要两个非重合顶点')
    starts, headings, turns, lengths = _arcs(vertices_xyb)
    if not np.isfinite(lengths).all() or lengths.min() < 1e-9:
        raise ValueError('外圈含无效或重合的 CAD 顶点')
    arcs = abs(turns) > 1e-9
    hard = np.zeros(len(starts), dtype=bool)
    gaps = []
    fractions = np.linspace(0., 1., 9)
    samples = starts[:, None] + _move(headings[:, None], turns[:, None] * fractions, lengths[:, None] * fractions)
    if hard_edges is not None and not hard_edges.is_empty:
        hard = shapely.distance(shapely.points(_xy(samples)), hard_edges).max(axis=1) <= .00001
    elif domain_boundary is not None and not domain_boundary.is_empty:
        hard = shapely.distance(shapely.points(_xy(samples)), domain_boundary).max(axis=1) < .01
    else:
        hard = ~arcs
    if hard.any() and domain_boundary is not None and not domain_boundary.is_empty:
        gaps = shapely.distance(shapely.points(_xy(samples[hard])), domain_boundary).max(axis=1) * 1000
    kinks = abs(np.degrees(np.angle(np.exp(1j * (headings - np.roll(headings + turns, 1))))))
    free_joins = ~(hard | np.roll(hard, 1))
    for point in (*wall_corners, *hard_corners):
        free_joins &= abs(starts - complex(*point)) > .00001
    landings = kinks[hard != np.roll(hard, 1)]
    angles = 180 - landings[landings > .5]
    threshold = max(58., profile['min_curb_angle_deg']) if profile else 58.
    free = arcs & ~hard
    orientation = 1 if shapely.is_ccw(shapely.LinearRing(sample_ring(vertices_xyb))) else -1
    turns_ccw = turns * orientation
    curved = turns_ccw[free]
    arc_lengths = lengths[free]
    radii = arc_lengths / abs(curved)
    convex, concave = radii[curved > 0], radii[curved < 0]
    flips = 0
    previous = 0
    for index in np.roll(np.arange(len(starts)), -int(np.argmax(hard))):
        if hard[index]:
            previous = 0
        elif free[index]:
            flips += int(previous * turns[index] < 0)
            previous = turns[index]
    if not hard.any() and len(curved) > 1:
        flips += int(curved[-1] * curved[0] < 0)
    density = 10 / arc_lengths.sum() if len(curved) else 0.
    radius_contrast = float(_contrast(np.minimum(radii, CONTRAST['max_radius_cap_for_contrast_m'])))
    length_contrast = float(_contrast(arc_lengths))
    contrast_check = len(curved) >= CONTRAST['min_free_arcs_for_check'] and flips >= 2
    warning = contrast_check and (radius_contrast < CONTRAST['min_radius_contrast_ratio'] or
                                  length_contrast < CONTRAST['min_length_contrast_ratio'])
    report = dict(
        vertex_count=len(starts), arc_count=len(curved), perimeter_m=round(float(lengths.sum()), 4),
        free_arc_length_m=round(float(arc_lengths.sum()), 4), min_arc_length_m=round(float(arc_lengths.min()), 3) if len(curved) else None,
        arcs_per_10m=round(float(len(curved) * density), 3), inflections=flips,
        inflections_per_10m=round(float(flips * density), 3),
        min_convex_radius_m=round(float(convex.min()), 3) if len(convex) else None,
        min_concave_radius_m=round(float(concave.min()), 3) if len(concave) else None,
        concave_to_convex_ratio=round(float(concave.min() / convex.min()), 3) if len(convex) and len(concave) else None,
        max_free_kink_deg=round(float(kinks[free_joins].max(initial=0.)), 5),
        min_hard_junction_angle_deg=round(float(angles.min()), 3) if len(angles) else None,
        curb_junction_deflections_deg=landings.round(3).tolist(), sharp_beak_count=int(np.count_nonzero(angles < threshold)),
        hard_edge_max_gap_mm=round(float(max(gaps)), 4) if len(gaps) else None,
        arc_radius_contrast_ratio=round(radius_contrast, 3), arc_length_contrast_ratio=round(length_contrast, 3),
        uniform_wave_warning=bool(warning), groundcover_style_class=profile['groundcover_class'] if profile else (
            'formal' if not len(curved) else 'large_arc' if density * len(curved) <= 2.3 else 'free_curve'),
    )
    if profile and profile.get('lawn') and hard.any() and (~hard).any():
        lawn = profile['lawn']
        order = np.roll(np.arange(len(hard)), -int(np.argmax(hard)))
        front = order[~hard[order]]
        controls = _held_marks(lawn, starts[front], headings[front], turns[front], lengths[front], orientation)
        if controls is None:
            raise ValueError('原生弧未满足草坪主肩、深湾的方向或点位约束')
        report['lawn'] = dict(tension=lawn['tension'], hold_m=lawn['hold_m'], controls=controls,
                              **_lawn_rhythm(turns_ccw[front], lengths[front]))
        if lawn.get('spaces'):
            from lawn_space import space_audit
            report['lawn']['spaces'] = space_audit(lawn['spaces'], Polygon(sample_ring(vertices_xyb, .00005)))
    return report


def design_issues(metrics, profile):
    low, high = profile['target_arcs_per_10m']
    checks = [
        (not low <= metrics['arcs_per_10m'] <= high, '自由边弧密度偏离场景目标'),
        (metrics['inflections_per_10m'] > profile['target_inflections_per_10m_max'], '反弯过密'),
        (metrics['max_free_kink_deg'] > .5, '自由边切向不连续'),
        ((metrics['hard_edge_max_gap_mm'] or 0.) > 1., '贴边误差超过 1 mm'),
        (metrics['sharp_beak_count'], '端部交角过尖'),
        (metrics['uniform_wave_warning'], '弧长或半径过于平均'),
        (metrics.get('lawn', {}).get('repeated_strokes'), '连续三笔同节奏，复核主肩和深湾'),
    ]
    for key, label in [('min_arc_length_m', '弧长'), ('min_convex_radius_m', '凸肩半径'),
                       ('min_concave_radius_m', '凹湾半径'), ('concave_to_convex_ratio', '凹凸半径比')]:
        if metrics[key] is not None:
            checks.append((metrics[key] < profile[key], label + '低于场景目标'))
    return [label for failed, label in checks if failed]

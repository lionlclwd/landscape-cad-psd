"""Metric planting-bed partition forms clipped to actual CAD planting areas."""
import json
import math
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, box as rect_box
from shapely.ops import unary_union

from .turtleback import NodedCurves, native_knots, planting_guide, subdivisions, value


CATALOG = json.loads((Path(__file__).resolve().parents[2] / "references/ground-patterns.json").read_text("utf8"))

# Periodic cubic B-spline control polygons in normalized local coordinates around (0, 0).
ORGANIC_BLOBS = {
    "amoeba_bi": [(-0.85, -0.15), (-0.72, -0.78), (-0.20, -0.88), (0.14, -0.34), (0.58, -0.68),
                  (0.95, -0.18), (0.86, 0.56), (0.36, 0.86), (-0.06, 0.42), (-0.48, 0.88), (-0.88, 0.48)],
    "kidney": [(-0.88, -0.12), (-0.64, -0.76), (-0.08, -0.52), (0.46, -0.82), (0.92, -0.22),
               (0.82, 0.54), (0.28, 0.86), (-0.34, 0.82), (-0.82, 0.46)],
    "crescent": [(-0.92, 0.10), (-0.54, -0.82), (0.18, -0.92), (0.88, -0.30),
                 (0.86, 0.42), (0.22, 0.14), (-0.34, 0.24), (-0.74, 0.68)],
    "peanut": [(-0.92, -0.06), (-0.74, -0.78), (-0.28, -0.74), (0.00, -0.30), (0.34, -0.82),
               (0.86, -0.62), (0.96, 0.04), (0.78, 0.74), (0.28, 0.82), (0.00, 0.34),
               (-0.34, 0.78), (-0.82, 0.62)],
    "clover3": [(-0.92, -0.38), (-0.68, -0.92), (-0.10, -0.84), (0.28, -0.44), (0.76, -0.58),
                (0.98, -0.02), (0.82, 0.68), (0.32, 0.88), (-0.06, 0.42), (-0.34, 0.94),
                (-0.78, 0.76), (-0.52, 0.12)],
    "cloud5": [(-1.03, .05), (-1.00, -.46), (-.70, -.63), (-.49, -.40), (-.49, -.85),
               (-.22, -1.06), (.01, -.84), (.03, -.42), (.30, -.44), (.42, -.95),
               (.70, -.96), (.82, -.50), (.76, -.22), (1.02, -.08), (1.03, .40),
               (.84, .71), (.54, .61), (.43, 1.04), (.04, .96), (-.15, .64),
               (-.43, .99), (-.78, .86), (-.74, .50), (-.97, .46)],
    "courtyard4": [(-1.07, -.61), (-1.00, .25), (-.69, .33), (-.52, .27),
                   (-.54, .79), (-.20, .98), (-.05, .60), (.16, .43), (.35, .84),
                   (.64, .93), (.86, .60), (.75, .25), (.99, .14), (1.02, -.24),
                   (.67, -.35), (.78, -.79), (.37, -.95), (.09, -.62), (-.27, -.97), (-.74, -.94)],
    "bulb": [(-0.84, -0.18), (-0.58, -0.84), (0.14, -0.92), (0.82, -0.48),
             (0.92, 0.22), (0.54, 0.86), (-0.22, 0.88), (-0.82, 0.46)],
}


def pattern_number(request, style):
    if request == "auto":
        patterns = {**CATALOG["styles"], **CATALOG.get("planting_scenes", {})}
        if style not in patterns:
            raise ValueError(f"场景 {style} 需指定地被形式 1–9")
        return patterns[style]
    if str(request) not in CATALOG["forms"]:
        raise ValueError(f"地被形式须为 auto 或 1–9，收到 {request!r}")
    return int(request)


def polygons(geom):
    if geom is None or geom.is_empty:
        return
    if geom.geom_type == "Polygon":
        if geom.area > 0:
            yield geom
    else:
        for g in getattr(geom, "geoms", ()):
            yield from polygons(g)


def clean_poly(geom):
    if geom is None or geom.is_empty:
        return Polygon()
    if not geom.is_valid:
        geom = shapely.make_valid(geom)
    parts = list(polygons(geom))
    return unary_union(parts) if parts else Polygon()


def bounds_on(shape, axis, normal):
    origin = np.asarray(shape.centroid.coords[0])
    uv = (shapely.get_coordinates(shape) - origin) @ np.column_stack((axis, normal))
    return origin, uv.min(axis=0), uv.max(axis=0)


class Frame:
    """Local metric frame: u in [0,1] along frontage, v in [0,1] from viewing front to rear."""

    def __init__(self, shape, axis, front):
        self.axis = np.asarray(axis, dtype=float)
        self.axis = self.axis / np.linalg.norm(self.axis)
        self.front = np.asarray(front, dtype=float)
        self.front = self.front / np.linalg.norm(self.front)
        self.back = -self.front
        self.origin, low, high = bounds_on(shape, self.axis, self.back)
        self.u0, self.v0 = float(low[0]), float(low[1])
        self.length = max(float(high[0] - low[0]), 1e-6)
        self.width = max(float(high[1] - low[1]), 1e-6)

    def xy(self, uv):
        arr = np.asarray(uv, dtype=float)
        return (self.origin + (self.u0 + arr[..., 0:1] * self.length) * self.axis
                + (self.v0 + arr[..., 1:2] * self.width) * self.back)

    def poly(self, uv_ring):
        return clean_poly(Polygon(self.xy(uv_ring)))

    def box(self, u0, v0, u1, v1):
        return self.poly([(u0, v0), (u1, v0), (u1, v1), (u0, v1)])


def index_cubics(curves, steps, points, index, closed=False):
    keys = [tuple(p) for p in points]
    if closed:
        keys.append(keys[0])
    start = 0
    for curve, n in zip(curves, steps):
        for i in range(n):
            a, b = keys[start + i], keys[start + i + 1]
            index[a, b] = curve, i / n, (i + 1) / n
            index[b, a] = curve, (i + 1) / n, i / n
        start += n


def closed_bspline(xy_ctrl, tolerance, index=None):
    p = np.asarray(xy_ctrl, dtype=float)
    a, c, d = (np.roll(p, shift, axis=0) for shift in (1, -1, -2))
    curves = np.stack(((a + 4 * p + c) / 6, (2 * p + c) / 3, (p + 2 * c) / 3, (p + 4 * c + d) / 6), axis=1)
    steps = [subdivisions(cur, tolerance) for cur in curves]
    pts = np.vstack([value(cur, np.arange(n)[:, None] / n) for cur, n in zip(curves, steps)])
    if index is not None:
        index_cubics(curves, steps, pts, index, closed=True)
    return clean_poly(Polygon(pts))


def blob_polygon(frame, name, cx, cy, rx, ry, angle_deg, tolerance, index=None, scale=1.0):
    pts = np.asarray(ORGANIC_BLOBS[name], dtype=float)
    rad = math.radians(angle_deg)
    rot = np.array([[math.cos(rad), -math.sin(rad)], [math.sin(rad), math.cos(rad)]])
    # Apply aspect-aware rotation in world coordinates so rounded lobes never shear into sharp spikes.
    center = frame.xy([cx, cy])
    local_m = pts * np.array([rx * frame.length * scale, ry * frame.width * scale])
    rotated = local_m @ rot.T
    world = center + rotated[:, 0:1] * frame.axis + rotated[:, 1:2] * frame.back
    return closed_bspline(world, tolerance, index)


def circle_polygon(frame, cx, cy, radius_m, tolerance, index=None):
    """Exact 4-segment cubic Bezier circle in world metric coordinates."""
    k = 4 * (math.sqrt(2) - 1) / 3
    center = frame.xy([cx, cy])
    ax, bk = frame.axis * radius_m, frame.back * radius_m
    curves = np.array([
        [center + ax, center + ax + k * bk, center + k * ax + bk, center + bk],
        [center + bk, center - k * ax + bk, center - ax + k * bk, center - ax],
        [center - ax, center - ax - k * bk, center - k * ax - bk, center - bk],
        [center - bk, center + k * ax - bk, center + ax - k * bk, center + ax],
    ])
    steps = [subdivisions(c, tolerance) for c in curves]
    pts = np.vstack([value(c, np.arange(n)[:, None] / n) for c, n in zip(curves, steps)])
    if index is not None:
        index_cubics(curves, steps, pts, index, closed=True)
    return clean_poly(Polygon(pts))


def catmull_open(xy_guides, tolerance):
    xy = np.asarray(xy_guides, dtype=float)
    ext = np.vstack([2 * xy[0] - xy[1], xy, 2 * xy[-1] - xy[-2]])
    curves = [np.array([a, a + (b - prev) / 6, b - (after - a) / 6, b])
              for prev, a, b, after in zip(ext, ext[1:], ext[2:], ext[3:])]
    steps = [subdivisions(c, tolerance) for c in curves]
    pts = np.vstack([*[value(c, np.arange(n)[:, None] / n) for c, n in zip(curves, steps)], curves[-1][-1:]])
    return curves, steps, pts


def wave_halfplane(frame, uv_guides, shift_v, tolerance, keep_back=True, index=None):
    guides = np.asarray(uv_guides, dtype=float).copy()
    guides[:, 1] += shift_v
    curves, steps, pts = catmull_open(frame.xy(guides), tolerance)
    if index is not None:
        index_cubics(curves, steps, pts, index, closed=False)
    far_v = 4.5 if keep_back else -3.5
    cap = frame.xy([(guides[-1, 0], far_v), (guides[0, 0], far_v)])
    return clean_poly(Polygon(np.vstack([pts, cap])))


def bisect_area(shape, target, evaluator, lo, hi, increasing=True, steps=29):
    """Monotonic bisection returning (param, mask_result) matching target area within ~1e-8."""
    for _ in range(steps):
        mid = (lo + hi) * 0.5
        area = shape.intersection(evaluator(mid, None)).area
        if (area < target) == increasing:
            lo = mid
        else:
            hi = mid
    return (lo + hi) * 0.5


# Signature wave guide curves across u in [-0.35, 1.35] for forms 4, 5, 6.
WAVE_PROFILES = {
    4: [(-0.30, 0.36), (-0.12, 0.24), (0.04, 0.16), (0.17, 0.42), (0.31, 0.54),
        (0.45, 0.30), (0.58, 0.10), (0.72, 0.20), (0.85, 0.48), (0.98, 0.34),
        (1.12, 0.14), (1.30, 0.26)],
    5: [(-0.30, 0.20), (-0.10, 0.10), (0.06, 0.24), (0.20, 0.58), (0.36, 0.52),
        (0.48, 0.14), (0.60, 0.26), (0.74, 0.62), (0.88, 0.44), (0.95, 0.08),
        (1.12, 0.16), (1.30, 0.28)],
    6: [(-0.30, 0.26), (-0.10, 0.22), (0.08, 0.50), (0.22, 0.44), (0.36, 0.18),
        (0.54, 0.14), (0.68, 0.34), (0.80, 0.12), (0.95, 0.20), (1.12, 0.36),
        (1.30, 0.28)],
}


def form1_cutout(frame, t):
    """White triangular V-wedges rising monotonically from v=0 as t goes 0 -> 1."""
    if t <= 0:
        return Polygon()
    k = max(1, min(6, round(frame.length / (frame.width * 1.25))))
    slot = 1.0 / k
    if t <= 0.62:
        p = t / 0.62
        peak = 1.05 * p
        base_hw = slot * (0.04 + 0.34 * p)
        top_hw = slot * 0.015 * p
    else:
        q = (t - 0.62) / 0.38
        peak = 1.05 + 0.25 * q
        base_hw = slot * (0.38 + 0.20 * q)
        top_hw = slot * (0.015 + 0.565 * q)
    wedges = []
    for i in range(k):
        uc = (i + 0.5) * slot
        wedges.append(frame.poly([
            (uc - base_hw, -0.08), (uc + base_hw, -0.08),
            (uc + top_hw, peak), (uc - top_hw, peak)
        ]))
    return clean_poly(unary_union(wedges))


def form7_islands(frame, scale, tolerance, index=None):
    """Two asymmetric lobed islands opening a continuous channel at typical coverage."""
    if scale <= 0:
        return Polygon()
    # Keep crisp channels between islands at normal coverages while allowing monotonic fill near 100%.
    parts = [
        blob_polygon(frame, "clover3", .72, .58, .34, .65, 0., tolerance, index, scale=scale),
        blob_polygon(frame, "amoeba_bi", .11, .48, .23, .67, -10., tolerance, index, scale=scale),
    ]
    return clean_poly(unary_union(parts))


def form8_cloud(frame, scale, tolerance, index=None):
    """Broad 5-lobed organic cloud mass centered in the upper-middle field."""
    if scale <= 0:
        return Polygon()
    return blob_polygon(frame, "cloud5", 0.52, 0.59, 0.54, 0.52, 0.0, tolerance, index, scale=scale)


def form9_courtyard(frame, scale, tolerance, index=None):
    """Deep multi-lobed organic white courtyard void opening from the viewing front."""
    if scale <= 0:
        return Polygon()
    return blob_polygon(frame, "courtyard4", 0.52, 0.24, 0.34, 0.44, 0.0, tolerance, index, scale=scale)


class Front:
    """An open sequence of lines or cubics and a movable half-plane behind it."""

    def __init__(self, shape, axis, normal, kind, tolerance, phase=0., amplitude=1.):
        origin, low, high = bounds_on(shape, axis, normal)
        length, width = high - low
        self.normal = normal
        self.controls = []
        self.steps = []
        if kind == "straight":
            self.points = origin + np.array([low[0] - length * .05, high[0] + length * .05])[:, None] * axis
        elif kind == "branch":
            guides = np.array([[-.07, -.11], [.22, .33], [.62, -.29], [1.07, .05]])
            hand = -1 if phase > .49 else 1
            ctrl = (origin + (low[0] + guides[:, :1] * length) * axis
                    + guides[:, 1:] * min(width * .58, length * .75) * amplitude * hand * normal)
            self.controls = [ctrl]
            self.steps = [subdivisions(ctrl, tolerance)]
            self.points = np.vstack([value(ctrl, np.arange(self.steps[0])[:, None] / self.steps[0]), ctrl[-1:]])
        elif kind in ("spine", "return", "cap"):
            hand = -1. if phase > .5 else 1.
            effective_width = min(width, 1.65*shape.area/length)
            guide = planting_guide(length, effective_width, kind, hand, amplitude, phase)
            guide_xy = origin + (low[0]+guide[:, :1])*axis + guide[:, 1:]*normal
            self.controls, self.steps, self.points = catmull_open(guide_xy, tolerance)
        else:
            frame = Frame(shape, axis, -normal)
            guides = np.asarray(WAVE_PROFILES.get(kind, WAVE_PROFILES[4]), dtype=float)
            guides = guides.copy()
            guides[:, 1] = (guides[:, 1] - 0.30) * amplitude + 0.30
            self.controls, self.steps, self.points = catmull_open(frame.xy(guides), tolerance)
        v = (self.points - origin) @ normal
        self.interval = (low[1] - v.max() - tolerance, high[1] - v.min() + tolerance)
        self.floor = self.points[[-1, 0]] - (v[[-1, 0]] - low[1] + 3 * width)[:, None] * normal

    def cut(self, shape, fraction, index, *, record_seam=False):
        lo, hi = self.interval
        target = fraction * shape.area
        for _ in range(29):
            level = (lo + hi) / 2
            points = self.points + level * self.normal
            mask = Polygon(np.vstack((points, self.floor)))
            left = shape.intersection(mask)
            if left.area < target:
                lo = level
            else:
                hi = level
        if self.controls and index is not None:
            shifted = [c + level * self.normal for c in self.controls]
            index_cubics(shifted, self.steps, points, index, closed=False)
        if record_seam:
            self.seam = LineString(points).intersection(shape)
        return clean_poly(left), clean_poly(shape.difference(mask))


def footprint(shape, fraction, axis, front, number, tolerance, index):
    """Leave unplanted space on the viewing side at the exact requested overall coverage."""
    if fraction <= 0:
        return Polygon()
    if fraction >= 1:
        return shape
    frame = Frame(shape, axis, front)
    target = fraction * shape.area
    if number in (2, 3):
        # Keep a complete step/key-fret across the available depth.
        level = bisect_area(shape, target, lambda v, _: frame.box(-.1, v, 1.1, 1.1),
                            0., 1., increasing=False)
        return clean_poly(shape.intersection(frame.box(-.1, level, 1.1, 1.1)))
    if number == 1:
        t = bisect_area(shape, target, lambda v, _: shape.difference(form1_cutout(frame, v)),
                        0., 1., increasing=False)
        return clean_poly(shape.difference(form1_cutout(frame, t)))
    if number in (4, 5, 6):
        guides = WAVE_PROFILES[number]
        shift = bisect_area(shape, target, lambda s, idx: wave_halfplane(frame, guides, s, tolerance, True, idx),
                            -1.4, 1.8, increasing=False)
        mask = wave_halfplane(frame, guides, shift, tolerance, True, index)
        return clean_poly(shape.intersection(mask))
    if number == 7:
        hi = 1.2
        while shape.intersection(form7_islands(frame, hi, tolerance)).area < target and hi < 12.0:
            hi *= 1.8
        s = bisect_area(shape, target, lambda v, idx: form7_islands(frame, v, tolerance, idx), 0.0, hi, increasing=True)
        return clean_poly(shape.intersection(form7_islands(frame, s, tolerance, index)))
    if number == 8:
        hi = 1.2
        while shape.intersection(form8_cloud(frame, hi, tolerance)).area < target and hi < 12.0:
            hi *= 1.8
        s = bisect_area(shape, target, lambda v, idx: form8_cloud(frame, v, tolerance, idx), 0.0, hi, increasing=True)
        return clean_poly(shape.intersection(form8_cloud(frame, s, tolerance, index)))
    # Form 9: organic multi-lobed courtyard opening on the viewing side.
    hi = 1.4
    while shape.difference(form9_courtyard(frame, hi, tolerance)).area > 1e-6 and hi < 14.0:
        hi *= 1.8
    s = bisect_area(shape, target, lambda v, idx: shape.difference(form9_courtyard(frame, v, tolerance, idx)),
                    0.0, hi, increasing=False)
    return clean_poly(shape.difference(form9_courtyard(frame, s, tolerance, index)))


def _role_slots(rows):
    """Map species rows to (dark_primary, mid_secondary, light_accent) preserving caller ordering."""
    front_first = isinstance(rows[0][0], dict) and "tier" in rows[0][0]
    if front_first:
        ordered = [r[0] for r in rows]
        light = ordered[0]
        dark = ordered[-1]
        mid = ordered[len(ordered) // 2] if len(ordered) >= 3 else dark
        weights = [r[1] for r in rows]
        light_share = weights[0] / sum(weights)
    else:
        ordered = [r[0] for r in rows]
        dark = ordered[0]
        light = ordered[-1]
        mid = ordered[1] if len(ordered) >= 3 else light
        weights = [r[1] for r in rows]
        light_share = weights[-1] / sum(weights)
    return dark, mid, light, light_share, ordered


def _assign_layered(mass, regions, fallback_role, minimum):
    """Clip prioritized (role, mask) regions inside mass with zero overlap and zero gap."""
    remaining = clean_poly(mass)
    faces = []
    for role, mask in regions:
        if remaining.is_empty:
            break
        piece = clean_poly(remaining.intersection(mask))
        if piece.area > 1e-7:
            for poly in polygons(piece):
                faces.append((role, poly))
            remaining = clean_poly(remaining.difference(piece))
    if remaining.area > 1e-7:
        for poly in polygons(remaining):
            faces.append((fallback_role, poly))
    if minimum > 0 and len(faces) > 1:
        faces = merge_fragments(faces, minimum)
    return faces


def _graph_color_pockets(pockets, rows):
    """Assign species across interlocking jigsaw pockets so adjacent pockets always contrast."""
    n = len(pockets)
    if not n:
        return []
    if len(rows) == 1:
        return [(rows[0][0], p) for p in pockets]
    adj = [set() for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if pockets[i].boundary.intersection(pockets[j].boundary).length > 1e-4:
                adj[i].add(j)
                adj[j].add(i)
    total_area = sum(p.area for p in pockets)
    total_w = sum(w for _, w in rows)
    targets = [total_area * w / total_w for _, w in rows]
    used = [0.0] * len(rows)
    assigned = [None] * n
    order = sorted(range(n), key=lambda i: (-len(adj[i]), -pockets[i].area))
    for idx in order:
        neighbor_roles = {assigned[nb] for nb in adj[idx] if assigned[nb] is not None}
        area = pockets[idx].area
        best = None
        for k in range(len(rows)):
            conflict = 1 if k in neighbor_roles else 0
            deficit = (used[k] + area - targets[k]) / max(targets[k], 1e-6)
            key = (conflict, deficit, used[k])
            if best is None or key < best[0]:
                best = (key, k)
        k = best[1]
        assigned[idx] = k
        used[k] += area
    return [(rows[assigned[i]][0], pockets[i]) for i in range(n)]


def _partition_form1(mass, frame, frontage, rows, minimum):
    dark, mid, light, light_share, ordered = _role_slots(rows)
    void = clean_poly(frontage.difference(mass))
    if void.area > 0.01 * frontage.area:
        # Continue the edging across the trough between triangular openings.
        k = max(1, min(6, round(frame.length / (frame.width * 1.25))))
        slot = 1.0 / k
        bridges = [frame.box((i+.5)*slot, -.06, (i+1.5)*slot, .005) for i in range(k-1)]
        trim_src = clean_poly(unary_union([void, *bridges]))
        target_trim = mass.area * min(0.36, max(0.16, 0.14 + 0.34 * light_share))
        d = bisect_area(mass, target_trim,
                        lambda r, _: trim_src.buffer(r, join_style="mitre", mitre_limit=8.0),
                        0.0, frame.width * 0.45, increasing=True)
        trim_outer = trim_src.buffer(d, join_style="mitre", mitre_limit=8.0)
        regions = [(light, trim_outer)]
        if len(ordered) >= 3:
            d2 = bisect_area(mass, min(mass.area * 0.68, target_trim * 2.1),
                             lambda r, _: trim_src.buffer(r, join_style="mitre", mitre_limit=8.0),
                             d, frame.width * 0.85, increasing=True)
            regions.append((mid, trim_src.buffer(d2, join_style="mitre", mitre_limit=8.0)))
        return _assign_layered(mass, regions, dark, minimum)
    # Full-bed folded V-ribbon when coverage == 1.0.
    k = max(1, min(6, round(frame.length / (frame.width * 1.25))))
    slot = 1.0 / k
    spine_uv = []
    for i in range(k):
        spine_uv.extend([(i * slot, 0.12), ((i + 0.5) * slot, 0.88)])
    spine_uv.append((1.0, 0.12))
    backbone = LineString(frame.xy(spine_uv))
    target_band = mass.area * min(0.42, max(0.20, light_share))
    d = bisect_area(mass, target_band,
                    lambda r, _: backbone.buffer(r, join_style="mitre", cap_style="flat", mitre_limit=8.0),
                    0.0, frame.width * 0.55, increasing=True)
    band = backbone.buffer(d, join_style="mitre", cap_style="flat", mitre_limit=8.0)
    regions = [(light, band)]
    if len(ordered) >= 3:
        upper = frame.poly([(0.0, 1.08), *spine_uv, (1.0, 1.08)])
        regions.append((dark, upper))
        return _assign_layered(mass, regions, mid, minimum)
    return _assign_layered(mass, regions, dark, minimum)


def _partition_form2(mass, frame, rows, minimum):
    """The two end panels open towards the back, with the middle panel facing forward."""
    dark, mid, light, _, ordered = _role_slots(rows)
    count = max(3, min(9, 2*round(frame.length/(frame.width*2.8)) + 1))
    slot = 1/count
    bar = min(.15*frame.width, .24*slot*frame.length)
    du, dv = bar/frame.length, bar/frame.width
    masks = []
    for i in range(count):
        left = i*slot + (du if i % 2 == 0 else 0)
        right = (i+1)*slot - (du if i < count-1 or i % 2 else 0)
        if i % 2:
            masks.append((mid if len(ordered) >= 3 else light, frame.box(left, -.05, right, 1-dv)))
        else:
            masks.append((light, frame.box(left, dv, right, 1.05)))
    return _assign_layered(mass, masks, dark, minimum)


def _partition_form3(mass, frame, rows, minimum):
    """Trace the opposing, interlocking 90-degree return paths as two unbroken strips."""
    dark, mid, light, _, ordered = _role_slots(rows)
    count = max(1, min(32, round(frame.length/(3.45*frame.width))))
    width = min(.16*frame.width, .095*frame.length/count)
    first = [( .03, 1.16), (.03, .09), (.185, .09), (.185, .90), (.525, .90), (.525, .45)]
    second = [(.342, .60), (.342, .09), (.653, .09), (.653, .92), (.865, .92), (.865, .27), (1.03, .27)]
    regions = []
    for i in range(count):
        for role, path in ((dark, first), (mid if len(ordered) >= 3 else dark, second)):
            # Continue the exiting lower leg up the next unit's first stem.
            if path is first and i:
                path = [(.03, .27), *first[1:]]
            line = LineString(frame.xy([((i+u)/count, v) for u,v in path]))
            regions.append((role, line.buffer(width/2, join_style="mitre", cap_style="flat")))
    if len(ordered) == 2:
        regions = [(dark, unary_union([mask for _, mask in regions]))]
    return _assign_layered(mass, regions, light, minimum)


def _partition_form4(mass, frame, rows, tolerance, index, minimum):
    """Deep sinuous dark wave ribbon backed by a sweeping upper mass and front nested crescent pockets."""
    dark, mid, light, _, ordered = _role_slots(rows)
    back_guides = [(-0.30, 0.78), (-0.10, 0.72), (0.08, 0.64), (0.24, 0.80), (0.40, 0.86),
                   (0.56, 0.68), (0.72, 0.62), (0.86, 0.78), (1.02, 0.74), (1.28, 0.68)]
    shift = bisect_area(mass, mass.area * 0.30,
                        lambda s, idx: wave_halfplane(frame, back_guides, s, tolerance, True, idx),
                        -0.65, 0.55, increasing=False)
    upper_back = wave_halfplane(frame, back_guides, shift, tolerance, True, index)
    # Nested crescent/comma pockets tucked inside the downward lobes of the sinuous front curve.
    lobe_outer_1 = blob_polygon(frame, "crescent", 0.58, 0.24, 0.16, 0.22, -10.0, tolerance, index)
    lobe_inner_1 = blob_polygon(frame, "bulb", 0.58, 0.27, 0.08, 0.11, -8.0, tolerance, index)
    lobe_outer_2 = blob_polygon(frame, "kidney", 0.07, 0.34, 0.12, 0.18, 18.0, tolerance, index)
    lobe_outer_3 = blob_polygon(frame, "crescent", 0.96, 0.22, 0.12, 0.20, 22.0, tolerance, index)
    if len(ordered) >= 3:
        regions = [
            (dark, upper_back),
            (dark, lobe_inner_1),
            (light, unary_union([lobe_outer_1, lobe_outer_2, lobe_outer_3])),
        ]
        return _assign_layered(mass, regions, mid, minimum)
    regions = [
        (dark, lobe_inner_1),
        (light, unary_union([upper_back, lobe_outer_1, lobe_outer_2, lobe_outer_3])),
    ]
    return _assign_layered(mass, regions, dark, minimum)


def _partition_form5(mass, frame, rows, tolerance, index, minimum):
    """Sweeping bulbous arm wrapping a focal subdivided circular pocket in the saddle + nested end-bulb."""
    dark, mid, light, _, ordered = _role_slots(rows)
    # Upper sweeping bulbous backdrop lobe dipping down into the middle saddle.
    upper_lobe = blob_polygon(frame, "amoeba_bi", 0.52, 0.88, 0.28, 0.34, 8.0, tolerance, index)
    # Focal circular cluster sitting at the waist between the upper lobe and the central arm.
    target_pt = Point(frame.xy([.49, .44]))
    radius = min(frame.width*.17, frame.length*.09)
    if not mass.contains(target_pt) or mass.boundary.distance(target_pt) < radius*1.05:
        inner = shapely.maximum_inscribed_circle(mass, tolerance=max(tolerance, frame.width*.001))
        target_pt = Point(inner.coords[0])
        radius = min(inner.length*.72, radius)
    uv = (np.asarray(target_pt.coords[0])-frame.origin) @ np.column_stack((frame.axis,frame.back))
    fcx, fcy = (uv - [frame.u0, frame.v0]) / [frame.length, frame.width]
    focal_circle = circle_polygon(frame, fcx, fcy, radius, tolerance, index)
    wedge_bot, other = Front(focal_circle, frame.axis, frame.back, "branch", tolerance).cut(focal_circle, .39, index)
    wedge_top, wedge_mid = Front(other, frame.back, frame.axis, "branch", tolerance).cut(other, .53, index)
    # Nested curved pocket tucked inside the right downward mushroom bulb.
    end_pocket = blob_polygon(frame, "kidney", 0.94, 0.22, 0.10, 0.18, -22.0, tolerance, index)
    if len(ordered) >= 3:
        regions = [
            (light, wedge_top),
            (dark, wedge_bot),
            (mid, wedge_mid),
            (light, end_pocket),
            (mid, upper_lobe),
        ]
        return _assign_layered(mass, regions, dark, minimum)
    regions = [
        (light, wedge_top),
        (dark, wedge_bot),
        (light, wedge_mid),
        (light, end_pocket),
        (light, upper_lobe),
    ]
    return _assign_layered(mass, regions, dark, minimum)


def _partition_form6(mass, frame, rows, tolerance, index, minimum):
    """Organic interlocking amoeba, kidney, peanut and crescent jigsaw puzzle with adjacency contrast."""
    specs = [
        ("amoeba_bi", 0.36, 0.46, 0.22, 0.29, -12.0),
        ("crescent", 0.24, 0.24, 0.19, 0.18, 16.0),
        ("kidney", 0.10, 0.46, 0.12, 0.24, -14.0),
        ("bulb", 0.30, 0.87, 0.29, 0.24, 6.0),
        ("peanut", 0.74, 0.80, 0.16, 0.26, 26.0),
        ("bulb", 0.93, 0.56, 0.13, 0.24, -10.0),
        ("kidney", 0.78, 0.22, 0.19, 0.24, 14.0),
    ]
    remaining = clean_poly(mass)
    pockets = []
    for name, cx, cy, rx, ry, ang in specs:
        if remaining.is_empty:
            break
        blob = blob_polygon(frame, name, cx, cy, rx, ry, ang, tolerance, index)
        piece = clean_poly(remaining.intersection(blob))
        if piece.area > 1e-7:
            pockets.extend(polygons(piece))
            remaining = clean_poly(remaining.difference(piece))
    if remaining.area > 1e-7:
        pockets.extend(polygons(remaining))
    tagged = [(i, p) for i, p in enumerate(pockets)]
    if minimum > 0 and len(tagged) > 1:
        tagged = merge_fragments(tagged, minimum)
    return _graph_color_pockets([p for _, p in tagged], rows)


def _partition_form7(mass, frame, frontage, rows, tolerance, index, minimum):
    """Floating asymmetric amoeba islands with offset edge-hugging kidney patches inside the main island."""
    dark, mid, light, _, ordered = _role_slots(rows)
    nested_kidney = blob_polygon(frame, "kidney", .83, .67, .24, .23, -18., tolerance, index)
    left_band = blob_polygon(frame, "kidney", .04, .69, .22, .53, -12., tolerance, index)
    void = clean_poly(frontage.difference(mass))
    if void.area <= 0.01 * frontage.area:
        # Full bed: place the 3-lobed light clover island + nested dark kidney inside a contrasting ground.
        clover = blob_polygon(frame, "clover3", 0.64, 0.54, 0.30, 0.38, 0.0, tolerance, index)
        regions = [(dark, clean_poly(clover.intersection(nested_kidney))), (light, clover)]
        return _assign_layered(mass, regions, mid if len(ordered) >= 3 else dark, minimum)
    if len(ordered) >= 3:
        regions = [(mid, nested_kidney), (dark, left_band)]
        return _assign_layered(mass, regions, light, minimum)
    regions = [(dark, unary_union([nested_kidney, left_band]))]
    return _assign_layered(mass, regions, light, minimum)


def _partition_form8(mass, frame, rows, tolerance, index, minimum):
    """Broad 5-lobed light outer cloud wrapping a pinched dark inner dumbbell cloud core strictly inside."""
    dark, mid, light, _, ordered = _role_slots(rows)
    inset_m = min(frame.width * 0.12, frame.length * 0.05)
    safe_core = clean_poly(mass.buffer(-inset_m))
    if safe_core.is_empty:
        return [(light, part) for part in polygons(mass)]
    domain = max(polygons(safe_core), key=lambda part: part.area)
    core_frame = Frame(domain, frame.axis, frame.front)
    for scale in (1., .84, .68, .52):
        candidate = blob_polygon(core_frame, "peanut", .52, .55, .38, .32, -8.,
                                 tolerance, scale=scale)
        if domain.covers(candidate):
            core = blob_polygon(core_frame, "peanut", .52, .55, .38, .32, -8.,
                                tolerance, index, scale=scale)
            break
    else:
        circle = shapely.maximum_inscribed_circle(domain, tolerance=max(tolerance, frame.width*.001))
        uv = (np.asarray(circle.coords[0])-frame.origin) @ np.column_stack((frame.axis, frame.back))
        u, v = (uv - [frame.u0, frame.v0]) / [frame.length, frame.width]
        core = circle_polygon(frame, u, v, circle.length*.75, tolerance, index)
    regions = [(dark, core)]
    if len(ordered) >= 3:
        regions.append((mid, core.buffer(.55*inset_m)))
    return _assign_layered(mass, regions, light, minimum)


def _partition_form9(mass, frame, rows, tolerance, index, minimum):
    """Crisp faceted straight-line dark outer corners transitioning into a soft multi-lobed light inner band."""
    dark, mid, light, _, ordered = _role_slots(rows)
    upper_facet = frame.poly([
        (0.16, 1.06), (0.50, 0.78), (0.64, 0.87), (0.80, 0.72), (1.06, 0.60), (1.06, 1.06)
    ])
    corner_facet = frame.poly([(-0.06, -0.06), (0.34, -0.06), (-0.06, 0.26)])
    facets = clean_poly(unary_union([upper_facet, corner_facet]))
    if len(ordered) >= 3:
        mid_band = frame.poly([
            (-0.06, 0.56), (0.28, 0.52), (0.52, 0.64), (0.78, 0.50), (1.06, 0.44),
            (1.06, 1.06), (-0.06, 1.06)
        ])
        regions = [(dark, facets), (mid, mid_band)]
        return _assign_layered(mass, regions, light, minimum)
    return _assign_layered(mass, [(dark, facets)], light, minimum)


def partition(shape, rows, axis, front, number, tolerance, index, minimum=0., phase=0., frontage=None):
    """Partition planted mass using the exact geometric grammar of groundcover forms 1-9."""
    if not rows or any(not math.isfinite(w) or w <= 0 for _, w in rows):
        raise ValueError("地被品种权重须为有限正数")
    mass = clean_poly(shape)
    if mass.is_empty:
        return []
    if len(rows) == 1:
        return [(rows[0][0], p) for p in polygons(mass)]
    ref = frontage if frontage is not None else mass
    frame = Frame(ref, axis, front)
    if number == 1:
        return _partition_form1(mass, frame, ref, rows, minimum)
    if number in (2, 3):
        active_frame = Frame(mass, axis, front)
        if number == 2:
            return _partition_form2(mass, active_frame, rows, minimum)
        return _partition_form3(mass, active_frame, rows, minimum)
    if number == 4:
        return _partition_form4(mass, frame, rows, tolerance, index, minimum)
    if number == 5:
        return _partition_form5(mass, frame, rows, tolerance, index, minimum)
    if number == 6:
        return _partition_form6(mass, frame, rows, tolerance, index, minimum)
    if number == 7:
        return _partition_form7(mass, frame, ref, rows, tolerance, index, minimum)
    if number == 8:
        return _partition_form8(mass, frame, rows, tolerance, index, minimum)
    if number == 9:
        return _partition_form9(mass, frame, rows, tolerance, index, minimum)
    raise ValueError(f"未知地被形式 {number}")


def merge_fragments(faces, minimum):
    """Absorb a sliver along its longest common edge, retaining at least one face per planting role."""
    faces = list(faces)
    for poly in sorted((p for _, p in faces if p.area < minimum), key=lambda p: p.area):
        source = next((i for i, (_, p) in enumerate(faces) if p is poly), None)
        if source is None:
            continue
        role = faces[source][0]
        if sum(r == role for r, _ in faces) < 2:
            continue
        candidates = [(poly.boundary.intersection(p.boundary).length, i)
                      for i, (_, p) in enumerate(faces) if i != source and poly.intersects(p)]
        length, other = max(candidates, default=(0., 0))
        if length > 0:
            combined = poly.union(faces[other][1])
            if combined.geom_type == "Polygon":
                faces[other] = faces[other][0], combined
                faces.pop(source)
    return faces


def common_lines(faces, index, *, fit_chord=False):
    """Recover each shared boundary once, including lines clipped by hard edges or holes."""
    shapes = [p for _, p in faces]
    search = shapely.STRtree(shapes)
    lines = []
    for i, poly in enumerate(shapes):
        for j in sorted(search.query(poly)):
            if j <= i:
                continue
            shared = shapely.line_merge(poly.boundary.intersection(shapes[j].boundary))
            for line in shapely.get_parts(shared):
                if line.geom_type == "LineString" and line.length > 1e-7:
                    lines.append(line)
    paths = [*lines, *(ring for poly in shapes for ring in (poly.exterior, *poly.interiors))]
    edges = NodedCurves(index, paths)
    return [dict(closed=line.is_ring, knots=native_knots(line, edges, closed=line.is_ring,
                                                        fit_chord=fit_chord)) for line in lines], edges

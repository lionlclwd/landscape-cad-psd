"""Fair cubic guides and physical planting checks for individual flower drifts, in metres."""
from dataclasses import dataclass
import math

import numpy as np
import shapely

from .turtleback import subdivisions, value


def cubic_radius(curve, samples=65):
    """Minimum sampled planar radius of curvature of one cubic Bézier span."""
    d = 3 * np.diff(curve, axis=0)
    t = np.linspace(0, 1, samples)[:, None]
    v = (1-t)**2*d[0] + 2*t*(1-t)*d[1] + t**2*d[2]
    a = 2*((1-t)*(d[1]-d[0]) + t*(d[2]-d[1]))
    cross = np.abs(v[:,0]*a[:,1] - v[:,1]*a[:,0])
    curved = cross > 1e-12
    return float(np.min(np.linalg.norm(v[curved], axis=1)**3/cross[curved])) if curved.any() else math.inf


def seam_limits(knots, closed=False):
    nodes = np.asarray(knots).reshape(-1,3,2)
    pairs = zip(nodes, np.roll(nodes,-1,axis=0)) if closed else zip(nodes[:-1],nodes[1:])
    radius, turn = math.inf, 0.
    directions = []
    for (_,start,outgoing),(incoming,end,_) in pairs:
        cubic = np.array([start,outgoing,incoming,end])
        radius = min(radius,cubic_radius(cubic,257))
        tangents = np.diff(cubic,axis=0)
        tangents = tangents[np.linalg.norm(tangents,axis=1)>1e-9]
        if len(tangents):
            directions.append((tangents[0],tangents[-1]))
    consecutive = list(zip(directions,directions[1:]))
    if closed and directions:
        consecutive.append((directions[-1],directions[0]))
    for (_,a),(b,_) in consecutive:
        cosine = a@b/(np.linalg.norm(a)*np.linalg.norm(b))
        turn = max(turn,math.degrees(math.acos(np.clip(cosine,-1,1))))
    return radius, turn


def natural_cubics(points):
    """Natural cubic interpolation with metre-length parameters and continuous second derivatives."""
    length = np.linalg.norm(np.diff(points, axis=0), axis=1)
    chord = length[:,None]
    slopes = np.diff(points, axis=0) / chord
    acc = np.zeros_like(points)
    if len(points) > 2:
        matrix = np.diag(2*(length[:-1]+length[1:]))
        matrix += np.diag(length[1:-1],1) + np.diag(length[1:-1],-1)
        acc[1:-1] = np.linalg.solve(matrix, 6*np.diff(slopes, axis=0))
    outgoing = slopes - chord*(2*acc[:-1]+acc[1:])/6
    incoming = slopes + chord*(acc[:-1]+2*acc[1:])/6
    return np.stack([points[:-1], points[:-1]+chord*outgoing/3,
                     points[1:]-chord*incoming/3, points[1:]], axis=1)


def fair_curve(guides, min_radius):
    points = np.asarray(guides, dtype=float)
    points = points[np.r_[True, np.linalg.norm(np.diff(points, axis=0), axis=1)>1e-7]]
    if len(points)<2:
        raise ValueError("分区导线过短")
    for _ in range(32):
        curves = natural_cubics(points)
        if min(cubic_radius(c) for c in curves) >= 1.06*min_radius:
            break
        h = np.linalg.norm(np.diff(points,axis=0),axis=1)
        weight = (h[:-1]/(h[:-1]+h[1:]))[:,None]
        chord = (1-weight)*points[:-2]+weight*points[2:]
        points[1:-1] += .4*(chord-points[1:-1])
        if np.linalg.norm(np.diff(points,axis=0),axis=1).min() < 1e-7:
            break
    steps = [subdivisions(c,.00025) for c in curves]
    sampled = np.vstack([*[value(c, np.arange(n)[:,None]/n) for c,n in zip(curves,steps)], curves[-1,-1]])
    return curves, steps, sampled


@dataclass(frozen=True)
class PlantingLimits:
    spacing: float
    width: float
    area: float
    plants: int
    radius: float

    @classmethod
    def from_spec(cls, spec, species=None):
        values = spec.get("spacing_m", .30)
        if isinstance(values, dict):
            plants = [species] if species else set(spec["front_plants"]+spec["back_plants"])
            if any(n not in values for n in plants):
                raise ValueError("花材缺少项目株距，请补齐 spacing_m")
            spacings = [float(values[n]) for n in plants]
            if not all(math.isfinite(s) and s>0 for s in spacings):
                raise ValueError("花材株距须为正数")
            spacing = max(spacings)
        else:
            spacing = float(values)
        width = float(spec.get("min_width_m", 2 * spacing))
        area = float(spec.get("min_patch_m2", 0.))
        count = spec.get("min_plants", 4)
        radius = float(spec.get("min_radius_m", .25))
        if type(count) is not int or count < 1 or not all(math.isfinite(v) and v>0 for v in (spacing,width,radius)):
            raise ValueError("须登记有效株距、连片宽度、最小转弯半径和成片株数")
        if not math.isfinite(area) or area < 0:
            raise ValueError("最小分块面积须为非负有限值")
        return cls(spacing, max(width,2*spacing), max(area, count*spacing**2), count, radius)

    def trial_positions(self, poly):
        """Place a square grid after half-spacing setback, in at least two populated rows."""
        best = np.empty((0,2))
        inside = poly.buffer(-self.spacing/2, quad_segs=16)
        if inside.is_empty:
            return best
        rect = np.array(poly.minimum_rotated_rectangle.exterior.coords)
        edges = np.diff(rect,axis=0)
        direction = max(edges,key=np.linalg.norm)
        origin = np.asarray(poly.centroid.coords[0])
        base_angle = round(math.atan2(direction[1],direction[0]) % (math.pi/2), 8)
        for rotation in (0, math.pi/4):
            theta = base_angle + rotation
            along = np.array([math.cos(theta),math.sin(theta)])
            axes = np.array([along, [-along[1],along[0]]])
            local = (np.asarray(poly.exterior.coords)-origin) @ axes.T
            low, high = local.min(axis=0), local.max(axis=0)
            for ox,oy in ((0,0),(.5,.5),(.5,0),(0,.5)):
                x = (np.arange(math.floor(low[0]/self.spacing),math.ceil(high[0]/self.spacing)+1)+ox)*self.spacing
                y = (np.arange(math.floor(low[1]/self.spacing),math.ceil(high[1]/self.spacing)+1)+oy)*self.spacing
                uv = np.stack(np.meshgrid(x,y),axis=-1)
                xy = uv @ axes + origin
                mask = shapely.contains_xy(inside,xy[...,0],xy[...,1])
                if (mask.sum(axis=1)>=2).sum() >= 2 and mask.sum() > len(best):
                    best = xy[mask]
        return best

    def capacity(self, poly):
        return len(self.trial_positions(poly))

    def fits(self, poly):
        if poly.geom_type!="Polygon" or poly.area+1e-7 < self.area:
            return False
        # A disc must travel through the body; a good bulb at one end cannot validate a thin neck.
        r = self.width/2
        core = poly.buffer(-r,quad_segs=24)
        if core.is_empty or core.geom_type!="Polygon":
            return False
        tip = poly.difference(core.buffer(r+self.spacing,quad_segs=24))
        if tip.area > .5*self.spacing**2 or tip.difference(core.buffer(r+1.5*self.spacing,quad_segs=24)).area > 1e-7:
            return False
        return self.capacity(poly) >= self.plants

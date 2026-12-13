"""Planting bed and groundcover outline geometry."""
import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import Polygon, box


# Design exercises after the long back, unequal shoulders and returning edge in the Ankang grass/shrub layer.
# Coordinates describe a periodic cubic B-spline control polygon in the bed's longitudinal/front axes.
PROFILES = {
    "long_back": [(-.58,-.07),(-.50,-.43),(-.27,-.50),(.04,-.20),(.35,-.28),
                  (.54,-.09),(.50,.19),(.30,.32),(.02,.43),(-.32,.48),(-.51,.29)],
    "double_shoulder": [(-.55,-.09),(-.43,-.38),(-.20,-.45),(.10,-.29),(.41,-.32),
                        (.56,-.07),(.44,.31),(.25,.39),(.08,.14),(-.08,.16),
                        (-.24,.52),(-.46,.49),(-.56,.26)],
    "returning": [(-.47,-.15),(-.30,-.44),(.02,-.40),(.32,-.49),(.54,-.27),
                  (.49,.01),(.26,.11),(.19,.46),(-.04,.51),(-.19,.34),(-.53,.24)],
}
BY_METHOD = {"ribbon":"long_back", "drift":"double_shoulder", "island":"returning"}

# Free outlines for newly designed borders. Coordinates are local control points, scaled by
# the proposed bed length and depth; surveyed edges still clip the resulting spline.
BORDER_OUTLINES = {
    "pocket": [(-.52,0),(-.43,-.34),(-.15,-.52),(.22,-.47),(.46,-.27),
               (.52,.05),(.33,.41),(.02,.51),(-.32,.39)],
    "islets": [(-.54,-.09),(-.45,-.43),(-.17,-.46),(.01,-.09),(.20,-.30),
               (.44,-.23),(.55,.04),(.40,.35),(.18,.41),(-.03,.13),(-.27,.53),(-.48,.32)],
    "scalloped": [(-.54,-.02),(-.48,-.40),(-.31,-.41),(-.19,-.17),(-.05,-.13),
                  (.11,-.40),(.28,-.46),(.46,-.29),(.52,-.02),(.46,.24),(.34,.31),
                  (.22,.12),(.12,.18),(-.02,.49),(-.17,.45),(-.28,.26),(-.43,.29)],
    "hook": [(-.53,.24),(-.42,-.07),(-.28,-.28),(-.19,-.53),(.05,-.51),
             (.29,-.26),(.51,.22),(.48,.49),(.31,.52),(.13,.31),(.03,.04),
             (-.11,-.02),(-.26,.27),(-.42,.45),(-.53,.43)],
    "bank": [(-.54,-.09),(-.47,-.34),(-.29,-.48),(-.08,-.46),(.12,-.35),
             (.29,-.45),(.48,-.29),(.55,-.02),(.42,.30),(.27,.41),(.12,.12),
             (-.04,.04),(-.21,.34),(-.39,.50),(-.53,.30)],
    "ripple": [(-.54,-.07),(-.42,-.40),(-.27,-.34),(-.15,-.18),(-.04,-.29),
               (.10,-.48),(.24,-.31),(.36,-.22),(.48,-.29),(.55,-.03),(.46,.28),
               (.32,.39),(.17,.28),(.07,.10),(-.06,.20),(-.17,.44),(-.31,.48),(-.43,.29)]
}


def cubic_controls(variant):
    p = np.asarray(PROFILES[variant] if variant in PROFILES else BORDER_OUTLINES[variant])
    a, c, d = (np.roll(p, shift, axis=0) for shift in (1, -1, -2))
    return np.stack(((a+4*p+c)/6, (2*p+c)/3, (p+2*c)/3, (p+4*c+d)/6), axis=1)


def value(curve, t):
    u = 1-t
    return u**3*curve[0]+3*u*u*t*curve[1]+3*u*t*t*curve[2]+t**3*curve[3]


def velocity(curve, t):
    u = 1-t
    return 3*(u*u*(curve[1]-curve[0])+2*u*t*(curve[2]-curve[1])+t*t*(curve[3]-curve[2]))


def subdivisions(curve, tolerance):
    # Maximum deviation of a chord from a twice differentiable curve <= max |B''| * dt² / 8.
    curvature_bound = 6*np.linalg.norm(np.diff(curve, n=2, axis=0), axis=1).max()
    return max(2, math.ceil(math.sqrt(curvature_bound/(8*tolerance))))


def planting_guide(length, width, kind, hand=1., strength=1., station=.5):
    """Dimension a shallow back, shoulder or return in the local CAD frame."""
    slenderness = width / length
    if kind == "spine":
        fractions = [-.18, .02, .21, .43, .64, .86, 1.18]
        offsets = [-.12, 0., .65, 1., .54, -.26, -.18]
        # Shallow source arcs: 98FC8 and 8B365. Use the deeper 85B63
        # radius family as the site opens out rather than repeating waves.
        rise = min(.36*width, (.018 + .13*min(.37, slenderness))*length)
    elif kind == "cap":
        fractions = [-.22, .02, .20, .44, .66, .88, 1.24]
        offsets = [-.27, -.16, .42, 1., .76, .16, -.15]
        rise = min(.52*width, .22*length)
    else:
        # A shoulder and its return each use part of the chord of the
        # dividing line. Let their deflections add on opposite sides.
        fractions = [-.22, .01, .23, .46, .65, .84, 1.22]
        offsets = [.23, .20, -.20, -.82, -1., -.36, .37]
        rise = min(.48*width, .19*length)
    stations = np.asarray(fractions)
    interior = (stations > 0.) & (stations < 1.)
    stations[interior] += (station - .5) * .28
    return np.column_stack((stations * length, np.asarray(offsets) * rise * hand * strength))


@dataclass
class Arch:
    origin: np.ndarray
    curves: np.ndarray
    steps: list
    points: np.ndarray

    @classmethod
    def at(cls, variant, origin, longitudinal, transverse, tolerance):
        curves = cubic_controls(variant) @ np.asarray([longitudinal, transverse])
        steps = [subdivisions(c, tolerance) for c in curves]
        points = np.vstack([value(c, np.arange(n)[:, None]/n) for c,n in zip(curves,steps)])
        return cls(np.asarray(origin), curves, steps, points)

    def polygon(self, factor):
        return Polygon(self.origin + self.points*factor)

    def index_edges(self, factor, index):
        points = self.origin + self.points*factor
        keys = [tuple(p) for p in points]
        keys.append(keys[0])
        start = 0
        for c, n in zip(self.curves, self.steps):
            segment = self.origin + factor*c
            for i in range(n):
                a, b = keys[start+i:start+i+2]
                index[a,b] = segment, i/n, (i+1)/n
                index[b,a] = segment, (i+1)/n, i/n
            start += n


class NodedCurves:
    """Recover each clipped chord and give every ring the same fixed junctions."""

    def __init__(self, index, paths):
        self.index = index
        self.hits = {}
        self.nodes = defaultdict(dict)
        if not index:
            return
        chords = [(a,b) for a,b in index if a < b]
        if not chords:
            return
        coords = np.asarray(chords)
        delta = coords[:,1] - coords[:,0]
        lengths = np.linalg.norm(delta, axis=1)
        tree = shapely.STRtree(shapely.linestrings(coords))
        epsilon = max(1e-9, np.abs(coords).max()*np.finfo(float).eps*32)
        for path in paths:
            points = list(path.coords)
            for a,b in zip(points, points[1:]):
                key = (a,b)
                if key in index or key in self.hits:
                    continue
                self.hits[key] = None
                midpoint = (np.asarray(a)+b)*.5
                candidates = sorted(tree.query(box(*(midpoint-epsilon), *(midpoint+epsilon))))
                for i in candidates:
                    root, tip = chords[i]
                    projection = ((np.asarray([a,b])-coords[i,0]) @ delta[i]) / lengths[i]**2
                    margin = epsilon / lengths[i]
                    if np.any(projection < -margin) or np.any(projection > 1+margin):
                        continue
                    if np.any(np.linalg.norm(coords[i,0]+projection[:,None]*delta[i]-[a,b], axis=1) > epsilon):
                        continue
                    curve, t0, t1 = index[root,tip]
                    ts = t0 + (t1-t0)*np.clip(projection,0,1)
                    self.hits[key] = curve, *ts
                    self.hits[b,a] = curve, *ts[::-1]
                    for t, point in zip(ts, (a,b)):
                        if point not in (root,tip):
                            self.nodes[id(curve)][float(t)] = point
                    break
        self.nodes = {key: sorted(nodes.items()) for key,nodes in self.nodes.items()}

    def get(self, key):
        return self.index.get(key) or self.hits.get(key)

    def splits(self, curve, t0, t1):
        lo, hi = sorted((t0,t1))
        pins = [(t, p) for t,p in self.nodes.get(id(curve), ()) if lo+1e-10 < t < hi-1e-10]
        return pins if t0 < t1 else pins[::-1]


def native_knots(ring, index, closed=True, fit_chord=False):
    """Rejoin consecutive full chords to their source cubic. Clipped endpoints and survey edges stay fixed."""
    points = list(ring.coords)
    spans = []
    for a,b in zip(points,points[1:]):
        hit = index.get((a,b))
        if hit is None:
            spans.append([a,b,None,0,0])
        else:
            curve,t0,t1 = hit
            if spans and spans[-1][2] is curve and abs(spans[-1][4] - t0) < 1e-10:
                spans[-1][1],spans[-1][4] = b,t1
            else:
                spans.append([a,b,curve,t0,t1])
    if isinstance(index, NodedCurves):
        noded = []
        for a,b,curve,t0,t1 in spans:
            pins = [(t0,a), *index.splits(curve,t0,t1), (t1,b)]
            noded.extend([p,q,curve,s,t] for (s,p),(t,q) in zip(pins,pins[1:]))
        spans = noded
    anchors = [span[0] for span in spans]
    if not closed:
        anchors.append(points[-1])
    knots = np.array([[a,a,a] for a in anchors], dtype=float)
    for i,(a,b,curve,t0,t1) in enumerate(spans):
        if curve is not None:
            dt = (t1-t0)/3
            outgoing, incoming = dt*velocity(curve,t0), dt*velocity(curve,t1)
            if fit_chord:
                # Carry the exact subarc onto its snapped endpoints by similarity. An
                # independent shift of each control distorts curvature on very short trims.
                chord = value(curve,t1)-value(curve,t0)
                target = np.subtract(b,a)
                length2 = chord @ chord
                if length2 > 1e-20:
                    real = (target @ chord)/length2
                    imag = (chord[0]*target[1]-chord[1]*target[0])/length2
                    transform = np.array([[real,-imag],[imag,real]])
                    outgoing, incoming = transform@outgoing, transform@incoming
            knots[i,2] = a + outgoing
            knots[(i+1)%len(knots),0] = b - incoming
    return knots.reshape(-1,6).tolist()


def flatten_knots(knots, tolerance):
    points = []
    nodes = np.asarray(knots).reshape(-1,3,2)
    for (_,a,out),(inc,b,_) in zip(nodes,np.roll(nodes,-1,axis=0)):
        if np.array_equal(a,out) and np.array_equal(b,inc):
            points.append([a])
        else:
            curve = np.array([a,out,inc,b])
            n = subdivisions(curve,tolerance)
            points.append(value(curve,np.arange(n)[:,None]/n))
    return np.vstack(points)

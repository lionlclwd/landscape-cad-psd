"""Design planting and contours in WCS metres. Input geometry and XY controls use source CAD units."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import ezdxf
import numpy as np
import shapely
from ezdxf import path as cadpath
from shapely import affinity
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box

from planting_design import CrownGrid, apportion, number, place_tier, polygons, shape_loops


CATALOG = Path(__file__).resolve().parents[1] / 'references/zhejiang-planting-scenes.json'
UNITS = {'mm': (4, .001), 'cm': (5, .01), 'm': (6, 1.), 'ft': (2, .3048), 'in': (1, .0254)}


def load(path):
    return json.loads(Path(path).read_text('utf-8-sig'))


def xy(point, scale=1.):
    if len(point) != 2 or not all(type(v) in (int, float) and math.isfinite(v) for v in point):
        raise ValueError(f'Expected a finite XY coordinate: {point!r}')
    return tuple(v * scale for v in point)


def positive(value, key):
    if number(value, key) == 0:
        raise ValueError(f'{key} must be positive')
    return value


def count(value, key):
    if type(value) is not int or value < 0:
        raise ValueError(f'{key} must be a nonnegative integer')
    return value


class Source:
    def __init__(self, cfg, folder):
        self.path = (folder / cfg['cad']).resolve() if cfg.get('cad') else None
        self.doc = ezdxf.readfile(self.path) if self.path else None
        unit = cfg.get('unit') or next((u for u, v in UNITS.items() if self.doc and v[0] == self.doc.units), None)
        if unit not in UNITS:
            raise ValueError('Supply a verified CAD unit (mm, cm, m, ft, in)')
        self.unit, (self.code, self.scale) = unit, UNITS[unit]
        if self.doc and self.doc.units not in (0, self.code):
            raise ValueError('Project unit conflicts with CAD $INSUNITS')
        if self.doc and not self.doc.units and not cfg.get('unit_basis'):
            raise ValueError('Unitless CAD needs a checked dimension or area in unit_basis')
        self.owner = self.doc.modelspace().layout_key if self.doc else None
        self.tolerance = positive(cfg.get('chord_m', .015), 'chord_m')

    def entity(self, handle):
        e = self.doc.entitydb.get(handle.upper()) if self.doc else None
        if e is None or e.dxf.owner != self.owner:
            raise ValueError(f'Expected a reviewed modelspace entity at {handle}')
        return e

    def vertices(self, ref, closed=False):
        if isinstance(ref, str):
            e = self.entity(ref)
            if e.dxftype() not in ('LINE','ARC','CIRCLE','ELLIPSE','SPLINE','LWPOLYLINE','POLYLINE'):
                raise ValueError(f'{ref} is not a supported curve')
            p = cadpath.make_path(e)
            if closed and not p.is_closed:
                raise ValueError(f'Open CAD boundary {ref}')
            points = [(v.x, v.y) for v in p.flattening(self.tolerance / self.scale)]
        else:
            points = ref
        return [xy(p, self.scale) for p in points]

    def area(self, row):
        boundary = row['boundary']
        if isinstance(boundary, str) and self.entity(boundary).dxftype() == 'HATCH':
            hatch = self.entity(boundary)
            if hatch.dxf.hatch_style != 0:
                raise ValueError(f'Review island style or supply explicit loops for HATCH {boundary}')
            rings = []
            for p in cadpath.from_hatch(hatch):
                if not p.is_closed:
                    raise ValueError(f'Open HATCH loop {boundary}')
                rings.append(Polygon([xy((v.x, v.y), self.scale) for v in p.flattening(self.tolerance/self.scale)]))
            if not rings or any(not p.is_valid for p in rings):
                raise ValueError(f'Invalid HATCH topology {boundary}')
            for i, a in enumerate(rings):
                if any(a.boundary.intersects(b.boundary) for b in rings[:i]):
                    raise ValueError(f'Crossing HATCH loops {boundary}')
            poly = shapely.symmetric_difference_all(rings) if len(rings) == 1 else Polygon()
            if len(rings) > 1:
                for ring in rings:
                    poly = poly.symmetric_difference(ring)
            holes = [Polygon(self.vertices(h, True)) for h in row.get('holes', [])]
            for hole in holes:
                if not hole.is_valid or not poly.contains_properly(hole):
                    raise ValueError('Invalid additional HATCH hole')
                poly = poly.difference(hole)
        else:
            poly = Polygon(self.vertices(boundary, True), [self.vertices(h, True) for h in row.get('holes', [])])
        if poly.is_empty or not poly.is_valid or poly.area <= 0:
            raise ValueError(f"Invalid area for {row.get('id','site')}: {shapely.is_valid_reason(poly)}")
        return poly


def pieces(shape, kind):
    if shape.geom_type == kind and not shape.is_empty:
        yield shape
    else:
        for part in getattr(shape, 'geoms', ()):
            yield from pieces(part, kind)


def major_angle(poly):
    ring = list(poly.minimum_rotated_rectangle.exterior.coords)
    _, a, b = max((math.dist(a, b), a, b) for a, b in zip(ring, ring[1:]))
    return math.degrees(math.atan2(b[1]-a[1], b[0]-a[0])) % 180


def split_ground(poly, names, weights, method, angle, rng, tol, minimum, *, island_input_order=False):
    """Cumulative masks share one seam. Solve area in the clipped face including holes."""
    if method not in ('ribbon', 'drift', 'island'):
        raise ValueError(f'Unknown ground line method {method}')
    origin = poly.centroid.coords[0]
    local = affinity.rotate(affinity.translate(poly, -origin[0], -origin[1]), -angle, origin=(0, 0))
    x0, y0, x1, y1 = local.bounds
    width, depth = x1-x0, y1-y0
    u = np.linspace(x0-1, x1+1, max(25, math.ceil((x1-x0+2)/math.sqrt(8*tol*max(1., width/8))) * 4))
    t = (u-x0)/width
    phase = rng.uniform(-1.8, 1.8, 3)
    free = local
    result = []
    # Outer plant community is the matrix around an island. Other methods read in edge-to-back order.
    order = range(len(names))
    if method == 'island' and not island_input_order:
        order = sorted(order, key=lambda i: weights[i])
    total = sum(weights)
    for j, i in enumerate(order):
        target = poly.area * weights[i] / total
        if j == len(names)-1:
            part = free
        else:
            amp = min(depth * (.11 if method == 'ribbon' else .24), width*.16)
            wave = amp * (.68*np.sin(t*5.4 + phase[0] + j*.55) + .32*np.sin(t*9 + phase[1] + j*.8))
            if method == 'island':
                center = local.representative_point(); cx, cy = center.coords[0]
                theta = np.linspace(0, math.tau, max(64, math.ceil(math.pi*math.sqrt(max(width,depth)/tol))))[:-1]
                radial = 1 + .14*np.cos(3*theta+phase[0]+j*.45) + .075*np.sin(2*theta+phase[1])
                cos = np.cos(theta)*radial*width*.5; sin = np.sin(theta)*radial*depth*.5
                def mask(level):
                    return Polygon(np.column_stack((cx+level*cos, cy+level*sin)))
                lo, hi = 0., 5.
            else:
                def mask(level):
                    return Polygon([(x0-1,y0-depth-2),(x1+1,y0-depth-2),
                                    *zip(u[::-1], (level+wave)[::-1])])
                lo, hi = y0-depth-1, y1+depth+1
            for _ in range(35):
                mid = (lo+hi)/2
                part = free.intersection(mask(mid))
                if part.area < target:
                    lo = mid
                else:
                    hi = mid
            free = free.difference(mask(mid))
        result.extend((names[i], p) for p in polygons(part) if p.area > 1e-9)
    # Reassign small remnants only across a positive common edge. Keep isolated beds addressable.
    result.sort(key=lambda item: item[1].area)
    for k, (name, patch) in enumerate(result):
        if patch.is_empty or patch.area >= minimum:
            continue
        neighbors = [(patch.boundary.intersection(q.boundary).length, n) for n, (_,q) in enumerate(result) if n != k and q.area >= patch.area]
        if neighbors and max(neighbors)[0] > tol:
            n = max(neighbors)[1]; species, other = result[n]
            result[n] = (species, other.union(patch)); result[k] = (name, Polygon())
    for name, shape in result:
        for q in polygons(shape):
            world = affinity.translate(affinity.rotate(q, angle, origin=(0,0)), *origin)
            yield name, world


def fit_mix(weights, catalog, zone, ground, explicit):
    result = {}
    for name, weight in weights.items():
        if name not in catalog or (catalog[name]['role']=='ground') != ground:
            raise ValueError(f'Unregistered or wrong layer: {name}')
        if not number(weight, f'{name} weight'):
            continue
        row = catalog[name]
        if zone['light'] in row['light'] and zone['water'] in row['water']:
            result[name] = weight
        elif explicit:
            raise ValueError(f"{zone['id']}: {name} conflicts with the supplied light or moisture class")
    return result


def draw_wood(zone, bed, mix, profile, catalog, src, grid, rng):
    is_row = zone['scene'] == 'street'
    explicit = zone.get('wood_count')
    if explicit is not None:
        count(explicit, 'wood_count')
    if explicit == 0:
        return []
    clearance = number(zone.get('setback_m', .25), 'setback_m')
    if is_row:
        if not zone.get('guide'):
            raise ValueError(f"{zone['id']}: street trees need the actual planting guide or wood_count=0")
        guide = LineString(src.vertices(zone['guide'])); step = positive(zone.get('spacing_m', 8), 'spacing_m')
        n = math.floor(guide.length/step)
        if guide.length == 0:
            raise ValueError('Zero-length planting guide')
        stations = [guide.interpolate((k+.5)*guide.length/n) for k in range(n)]
        wanted = n if explicit is None else explicit
    else:
        wanted = explicit if explicit is not None else math.floor(bed.area*profile['per_ha']/10000+.5)
    if not wanted:
        return []
    if not mix:
        if explicit is not None:
            raise ValueError(f"{zone['id']}: no suitable woody palette")
        return []
    names = sorted(mix, key=lambda name: -catalog[name]['crown_m'])
    rows = []
    quotas = apportion(wanted, [mix[k] for k in names]); phases = rng.uniform(0, math.tau, 3)
    if is_row:
        # Skip obstructions in situ. Never compress a fixed spacing to replace a missing tree.
        sequence = [name for name, n in zip(names, quotas) for _ in range(n)]; accepted = 0
        for point in stations:
            if accepted >= wanted: break
            name = sequence[accepted]; r = catalog[name]['crown_m']/2
            x, y = point.coords[0]
            if bed.contains(point) and bed.boundary.distance(point) >= r+clearance and grid.fits(x,y,r):
                grid.add(x,y,r); rows.append((name, [x,y])); accepted += 1
        if explicit is not None and len(rows) != explicit:
            raise ValueError(f"{zone['id']}: {len(rows)} available street stations, requested {explicit}")
    else:
        for name, n in zip(names, quotas):
            role = catalog[name]['role']; tier = {'tree':'high','small_tree':'mid','shrub':'low'}[role]
            settings = dict(tiers={tier:dict(crown_m=catalog[name]['crown_m'],height_m=None)},setback_m=clearance,
                            grove_scale_m=positive(zone.get('grove_m', 20),'grove_m'),grove_strength=.87)
            placed, _ = place_tier(tier, n, {zone['id']:bed}, settings, 1., grid, rng, phases)
            rows.extend((name, row['center']) for row in placed)
    return rows


def contours(cfg, src, site):
    result, coverage = [], []
    def add(line, z, kind, origin):
        for part in pieces(line.intersection(site), 'LineString'):
            if part.length > 1e-8:
                result.append(dict(id=f'C{len(result)+1:04}',kind=kind,source=origin,z_m=z,xy=list(part.coords)))
    for group in cfg.get('terrain', []):
        kind = group['kind']; origin = group.get('basis')
        if kind not in ('existing','proposed') or not origin:
            raise ValueError('Contours require kind existing/proposed and a datum/source basis')
        domain = src.area(group).intersection(site) if 'boundary' in group else site
        for row in group.get('lines', []):
            ref = row['line']; line = LineString(src.vertices(ref)); z = row.get('z_m')
            if isinstance(ref, str):
                e = src.entity(ref); pts = list(cadpath.make_path(e).flattening(src.tolerance/src.scale)); heights = [v.z*src.scale for v in pts]
                if max(heights)-min(heights) > 1e-5:
                    raise ValueError(f'{ref} has variable Z and is not a contour')
                if z is None and abs(heights[0]) > 1e-8: z = heights[0]
                if z is not None and abs(heights[0]) > 1e-8 and abs(z-heights[0]) > 1e-5:
                    raise ValueError(f'{ref} label conflicts with CAD Z')
            z = number(z, 'confirmed contour z_m', -math.inf)
            add(line.intersection(domain), z, kind, origin)
        if 'points' not in group:
            continue
        ptz = {}
        for x,y,z in group['points']:
            key = xy((x,y),src.scale); z=number(z,'spot elevation',-math.inf)
            if key in ptz and ptz[key] != z: raise ValueError('Two elevations at the same XY')
            ptz[key] = z
        hull = MultiPoint(list(ptz)).convex_hull
        if hull.area == 0: raise ValueError('TIN requires at least three non-collinear spot levels')
        interval = positive(group['interval_m'],'interval_m'); index = number(group.get('level_origin_m',0),'level origin',-math.inf)
        segments = {}; triangles = shapely.delaunay_triangles(MultiPoint(list(ptz)))
        for tri in triangles.geoms:
            verts = list(tri.exterior.coords); heights = [ptz[p] for p in verts]; low, high = min(heights), max(heights)
            if low == high: continue
            first, last = math.ceil((low-index)/interval-1e-10), math.floor((high-index)/interval+1e-10)
            if last-first > 10000: raise ValueError('Check terrain units and contour interval')
            for k in range(first,last+1):
                z = round(index+k*interval, 10); hits = set()
                for a,b,za,zb in zip(verts, verts[1:], heights, heights[1:]):
                    if za == z: hits.add(a)
                    if min(za,zb) < z < max(za,zb):
                        t = (z-za)/(zb-za); hits.add(tuple(round(v+t*(w-v),9) for v,w in zip(a,b)))
                if len(hits) == 2: segments.setdefault(z,[]).append(LineString(sorted(hits)))
        for z, lines in sorted(segments.items()):
            merged = shapely.line_merge(shapely.union_all(lines, grid_size=1e-8)); add(merged.intersection(domain),z,kind,origin)
        coverage.append(dict(kind=kind,basis=origin,domain_m2=domain.area,covered_m2=domain.intersection(hull).area))
    return result, coverage


def build(cfg, folder):
    src = Source(cfg, folder); library = load(CATALOG); catalog = {**library['species'], **cfg.get('species',{})}
    for name, s in catalog.items():
        if s['role'] == 'ground':
            if len(s['color']) != 6: raise ValueError(f'{name}: supply RRGGBB')
            int(s['color'],16)
            if 'density' in s:
                positive(s['density'],'density')
                if s.get('plant_unit') not in ('株','丛','盆') or not s.get('density_basis'):
                    raise ValueError('Supply plant_unit and density_basis with density')
        elif s['role'] in ('tree','small_tree','shrub'):
            positive(s['crown_m'],'crown_m')
        else: raise ValueError(f'Unknown role for {name}')
    site = src.area(cfg['site']); exclusions = [(r, src.area(r).intersection(site)) for r in cfg.get('exclude',[])]
    mask = site.difference(shapely.union_all([p for _,p in exclusions])); retained = []
    for i,r in enumerate(cfg.get('retain',[]), 1):
        center = r.get('xy')
        if 'handle' in r:
            e = src.entity(r['handle'])
            if e.dxftype() != 'INSERT': raise ValueError(f"Expected a tree INSERT at {r['handle']}")
            center = list(e.ocs().to_wcs(e.dxf.insert).xy)
        retained.append(dict(id=f'R{i:04}',source=r.get('handle','project'),center=xy(center,src.scale),
                             name=r.get('name','保留树'),crown_m=positive(r['crown_m'],'retained crown'),role='retained'))
    max_r = max([v['crown_m']/2 for v in [*catalog.values(),*retained] if 'crown_m' in v],default=.1)
    grid = CrownGrid(max_r,number(cfg.get('gap_m', .3),'gap_m'))
    for r in retained: grid.add(*r['center'],r['crown_m']/2)
    beds, ground, wood, occupied = [], [], [], Polygon()
    seed = count(cfg.get('seed',42),'seed'); ids = set()
    for zone in cfg['beds']:
        key = zone['id']; scene = zone['scene']
        if not isinstance(key,str) or not key.strip() or key in ids: raise ValueError('Supply unique bed IDs')
        if scene not in library['scenes'] or zone.get('light') not in ('sun','part','shade') or zone.get('water') not in ('dry','fresh','alternating','wet'):
            raise ValueError(f'{key}: supply a known scene, light and moisture zone')
        ids.add(key); profile=library['scenes'][scene]; shape=src.area(zone).intersection(mask)
        if shape.area <= 1e-8: raise ValueError(f'{key}: planting area empty after exclusions')
        if shape.intersection(occupied).area > max(1e-7,shape.area*1e-10): raise ValueError(f'{key}: overlapping planting beds')
        occupied = occupied.union(shape)
        ground_mix = fit_mix(zone.get('ground',profile['ground']),catalog,zone,True,'ground' in zone)
        if not ground_mix: raise ValueError(f'{key}: supply ground plants suitable for light and moisture')
        wood_mix = fit_mix(zone.get('wood',profile['wood']),catalog,zone,False,'wood' in zone)
        zone_seed = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big')
        streams = np.random.SeedSequence([seed,zone_seed]).spawn(2); grng,wrng=map(np.random.default_rng,streams)
        method = zone.get('method',profile['method']); start = len(ground)
        for poly in polygons(shape):
            angle = number(zone.get('angle_deg',major_angle(poly)), 'angle_deg', -math.inf)
            for name, q in split_ground(poly,list(ground_mix),list(ground_mix.values()),method,angle,grng,src.tolerance,
                                        number(zone.get('min_patch_m2',1.0),'min_patch_m2')):
                ground.append(dict(id=f'G{len(ground)+1:04}',bed=key,name=name,area_m2=q.area,loops=shape_loops(q)))
        qa = [Polygon(r['loops'][0],r['loops'][1:]) for r in ground[start:]]; union = shapely.union_all(qa)
        err = max(shape.symmetric_difference(union).area, sum(p.area for p in qa)-union.area)
        if not all(p.is_valid for p in qa) or err > max(1e-6, shape.area*1e-8): raise ValueError(f'{key}: invalid ground cover topology {err}')
        placements = draw_wood(zone,shape,wood_mix,profile,catalog,src,grid,wrng)
        for name,center in placements:
            wood.append(dict(id=f'W{len(wood)+1:04}',bed=key,name=name,center=center,crown_m=catalog[name]['crown_m'],role=catalog[name]['role']))
        beds.append(dict(id=key,scene=scene,source=zone['boundary'] if isinstance(zone['boundary'],str) else 'brief',
                         area_m2=shape.area,method=method,light=zone['light'],water=zone['water'],topology_error_m2=err))
    if not beds: raise ValueError('Supply at least one reviewed planting bed')
    terrain, coverage = contours(cfg,src,site)
    usage = {r['name'] for r in [*wood,*ground]}
    return dict(title=cfg['title'],unit=src.unit,unit_basis=cfg.get('unit_basis'),chord_m=src.tolerance,
                cad_sha256=hashlib.file_digest(src.path.open('rb'),'sha256').hexdigest() if src.path else None,
                site=[shape_loops(p) for p in polygons(site)], bounds=site.bounds, beds=beds, ground=ground, wood=wood,
                retain=retained,terrain=terrain,terrain_coverage=coverage,terrain_status='有高程依据' if cfg.get('terrain') else '缺少高程依据',
                context=[dict(id=r.get('id',''),role=r.get('role','paving'),loops=shape_loops(q)) for r,p in exclusions for q in polygons(p)],
                species={name:catalog[name] for name in sorted(usage)}, seed=seed)

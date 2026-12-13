"""Derive plan details from registered CAD geometry in the units of the source drawing."""
import math
from collections import defaultdict

from ezdxf import path as cadpath
from ezdxf.render.hatching import hatch_entity
from shapely.affinity import translate
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from hardscape import FACILITIES, automatic_footprints, footprint
from landscape_elements import GROUND_ELEMENTS
from site_light import resolve_global_light


def ring_points(circle):
    return [(p.x, p.y) for p in cadpath.make_path(circle).flattening(.003, segments=8)]


def find_tree_pits(doc, trees, config):
    """Confirm circular pits using a CAD tree, a planting disk and concentric hard edges."""
    tolerance = config['center_tolerance_m']
    circles = list(doc.modelspace().query('CIRCLE'))
    hard = [e for e in circles if e.dxf.layer == config['edge_layer']]
    disk_points, disks = [], []
    for hatch in doc.modelspace().query('HATCH'):
        if hatch.dxf.layer != config['planting_layer']:
            continue
        for loop in cadpath.from_hatch(hatch):
            poly = Polygon([(v.x, v.y) for v in loop.flattening(.004, segments=8)])
            if not poly.is_empty and poly.is_valid:
                disk_points.append(poly.centroid)
                disks.append((hatch, poly))
    centers = [Point(e.dxf.center.x, e.dxf.center.y) for e in hard]
    edge_index, disk_index = STRtree(centers), STRtree(disk_points)
    results = []
    for tree in trees:
        e = doc.entitydb[tree['handle']]
        center = Point(e.dxf.center.x, e.dxf.center.y)
        rings = sorted((hard[i] for i in edge_index.query(center, predicate='dwithin', distance=tolerance)),
                       key=lambda c: (c.dxf.radius, c.dxf.handle))
        if len(rings) < 2:
            continue
        inner, outer = rings[:2]
        if outer.dxf.radius - inner.dxf.radius <= tolerance:
            continue
        expected = Polygon(ring_points(inner))
        matches = [(disks[i][0], disks[i][1]) for i in disk_index.query(center, predicate='dwithin', distance=tolerance)
                   if expected.boundary.hausdorff_distance(disks[i][1].boundary) <= tolerance]
        if len(matches) == 1:
            results.append(dict(tree=e.dxf.handle, planting=matches[0][0].dxf.handle,
                                inner=inner.dxf.handle, outer=outer.dxf.handle))
    return results


def line_parts(geometry):
    if geometry.geom_type == 'LineString' and not geometry.is_empty:
        yield list(geometry.coords)
    else:
        for part in getattr(geometry, 'geoms', []):
            yield from line_parts(part)


def collect_site_details(doc, cfg, trees, geom, project, region):
    details = dict(footprints=[], planters=[], linework=[])
    projected = defaultdict(list)
    role_groups = dict(wall='walls', wall_top='wall_tops', stone_paving='hardscape_paving',
                       landscape_rock='rocks', sign_graphic='sign_graphics')
    role_groups.update({role: role for role in (*FACILITIES, *GROUND_ELEMENTS)})
    reviewed = cfg.get('hardscape_objects', [])
    occurrences = [(rule, *footprint(doc, rule)) for rule in reviewed]
    if geom.get('site') and cfg.get('auto_hardscape', True):
        site = unary_union([region(item['loops']) for item in geom['site']])
        occurrences.extend(automatic_footprints(doc, site, project, {tuple(r['path']) for r in reviewed}))
    for index, (rule, role, rings) in enumerate(occurrences):
        group = role_groups[role['role']]
        item = dict(name='/'.join(rule['path'])+' '+rule['name'], color=rule['color'],
                    loops=[[project(p) for p in ring] for ring in rings])
        if group in GROUND_ELEMENTS and index >= len(reviewed) and role['finish'] == 'stone':
            item['palette_role'] = 'stone'
        if lines := role.get('tread_lines'):
            item['tread_lines'] = [[project(point) for point in line] for line in lines.values()]
        geom.setdefault(group, []).append(item)
        details['footprints'].append(dict(rule=rule, group=group, name=item['name'], **role))
    if cfg.get('tree_pits'):
        for pit in find_tree_pits(doc, trees, cfg['tree_pits']):
            ring_pair = [ring_points(doc.entitydb[pit[key]]) for key in ('outer', 'inner')]
            name = pit['outer'] + ' 树池收边'
            geom.setdefault('planter_rims', []).append(dict(name=name, color=cfg['tree_pits']['color'],
                                                            loops=[[project(p) for p in ring] for ring in ring_pair]))
            details['planters'].append(dict(pit, name=name))
    for rule in cfg.get('detail_linework', []):
        lines, handles, block_paths = [], [], []
        if rule.get('hatch_pattern'):
            entities = [e for e in doc.modelspace().query('HATCH')
                        if e.dxf.layer == rule['layer'] and e.dxf.pattern_name == rule['hatch_pattern']]
        elif rule.get('block'):
            entities = [e for e in doc.modelspace().query('INSERT')
                        if e.dxf.layer == rule['layer'] and e.dxf.name == rule['block']]
        else:
            entities = [e for e in doc.modelspace() if e.dxf.layer == rule['layer'] and
                        e.dxftype() in ('LINE','ARC','LWPOLYLINE','POLYLINE','SPLINE')]
        mask = None
        if rule.get('clip_to_planting'):
            fields = [region(o['loops']) for o in geom['fields'] if o['name'].split()[0] in rule['field_ids']]
            fields.extend(region(o['loops']) for o in geom.get('planting', []))
            exclude = [region(o['loops']) for k in ('parking','extra','paving','court_base','planter_rims')
                       for o in geom.get(k, [])]
            mask = unary_union(fields).difference(unary_union(exclude))
        def strokes(entity):
            if entity.dxftype() == 'HATCH' and rule.get('hatch_pattern'):
                for a, b in hatch_entity(entity, jiggle_origin=False):
                    if a.distance(b) > 1e-8:
                        yield [project(a), project(b)]
            elif entity.dxftype() == 'INSERT':
                for occurrence in entity.multi_insert() if entity.mcount > 1 else [entity]:
                    for part in occurrence.virtual_entities():
                        yield from strokes(part)
            elif entity.dxftype() in ('LINE','ARC','LWPOLYLINE','POLYLINE','CIRCLE','SPLINE','ELLIPSE'):
                points = [project(v) for v in cadpath.make_path(entity).flattening(.025, segments=4)]
                if len(points) >= 2 and (points[0] != points[-1] or len(points) >= 4):
                    yield points
        source_z=set()
        for entity in entities:
            paths = list(strokes(entity))
            if mask is not None:
                paths = [line for points in paths for line in line_parts(LineString(points).intersection(mask))]
            if paths:
                handles.append(entity.dxf.handle)
                lines.extend(paths)
                if rule.get('block'):
                    block_paths.append((rule['color'],rule['width_px'],paths))
                if mask is not None:
                    source_z.update(round(v.z,5) for v in cadpath.make_path(entity).flattening(.025,segments=4))
        if not lines:
            raise ValueError('Empty registered CAD linework: '+rule['name'])
        projected[rule['name']] = block_paths or [(rule['color'], rule['width_px'], lines)]
        details['linework'].append(dict(name=rule['name'], handles=handles, paths=len(lines), layer=rule['layer'],
                                        block=rule.get('block'), pattern=rule.get('hatch_pattern'),
                                        layer_off=doc.layers.get(rule['layer']).is_off()))
        if source_z:
            details['linework'][-1].update(source_z_range=[min(source_z),max(source_z)],distinct_z=len(source_z))
    return details, projected


def facility_shadow_shape(footprint, offset, frame, role):
    """Cast each polygon along one vector. An overhead canopy casts from its raised plane."""
    dx, dy = offset
    polygons = [footprint] if footprint.geom_type == 'Polygon' else footprint.geoms
    parts = [translate(footprint, xoff=dx, yoff=dy)]
    if role != 'pergola':
        for polygon in polygons:
            for ring in (polygon.exterior, *polygon.interiors):
                points = list(ring.coords)
                for (x, y), (u, v) in zip(points, points[1:]):
                    face = Polygon([(x, y), (u, v), (u + dx, v + dy), (x + dx, y + dy)])
                    if face.area > 1e-7:
                        parts.append(face)
    return unary_union(parts).difference(footprint).intersection(box(*frame))


def prepare_facilities(cfg, geom, details, trees, region, global_light=None):
    facilities = [item for item in details['footprints'] if item['role'] in FACILITIES]
    if not facilities:
        return []
    light = global_light or resolve_global_light(cfg, trees)
    altitude = float(light['altitude_deg'])
    tree_preset = cfg['training'].get('shadow_preset', {})
    sdx, sdy = light['shadow_dir']
    px_per_m = cfg['dpi'] / 25.4 * 1000 / cfg['scale']
    paint = cfg.get('paint', {})
    opacity = .38 if paint.get('dark') else .34
    blend_mode = tree_preset.get('blend_mode', 'multiply')
    color = (tree_preset.get('cast_color_hex') or ('0C111B' if paint.get('dark') else '2B3A1E')).lstrip('#')
    tops = {row['name']: row for role in FACILITIES for row in geom.get(role, ())}
    shadows = []
    for item in facilities:
        role, rule = item['role'], item['rule']
        top = tops[item['name']]
        if paint.get('dark') and rule['color'] == FACILITIES[role][2]:
            top['color'] = {'management_building':'596575', 'restroom':'657A84',
                            'stone_bench':'938E82', 'pergola':'7F705F', 'sculpture':'8C8476'}[role]
        height = float(rule.get('height_m', FACILITIES[role][3]))
        if not math.isfinite(height) or height <= 0:
            raise ValueError('Facility height must be a positive finite value: ' + item['name'])
        travel = height * px_per_m / math.tan(math.radians(altitude))
        offset = [travel * sdx, travel * sdy]
        footprint_shape = region(top['loops'])
        shadow = facility_shadow_shape(footprint_shape, offset, cfg['map_frame'], role)
        pieces = [shadow] if shadow.geom_type == 'Polygon' else getattr(shadow, 'geoms', ())
        loops = [list(ring.coords)[:-1] for polygon in pieces if polygon.geom_type == 'Polygon'
                 and polygon.area > .01 for ring in (polygon.exterior, *polygon.interiors)]
        if loops:
            name = item['name'] + ' · 投影'
            layer_opacity = round(255 * opacity * (.74 if role == 'pergola' else 1.0))
            shadows.append(dict(name=name, loops=loops, color=color, layer_opacity=layer_opacity,
                                blend_mode=blend_mode))
            item['shadow'] = dict(name=name, offset_px=offset, height_m=height,
                                  height_basis='project' if 'height_m' in rule else 'presentation_default',
                                  light_altitude_deg=altitude, shadow_dir=[sdx, sdy],
                                  blend_mode=blend_mode, frame=cfg['map_frame'], layer_opacity=layer_opacity)
    return shadows


def bind_stone_finishes(cfg, details):
    """Give confirmed horizontal stone a presentation texture unless the brief supplies one."""
    treatments = defaultdict(list)
    rules = cfg['training']['surfaces']
    for item in details['footprints']:
        group, rule = item['group'], item['rule']
        if item['finish'] != 'stone' or item['role'] not in ('wall_top','stone_paving'):
            continue
        key = '/'.join(rule['path'])
        if any(group in r['groups'] and ('ids' not in r or key in r['ids']) for r in rules):
            continue
        if item['role'] == 'wall_top':
            asset = 'STONE-light-coping'
        else:
            asset = 'STONE-random-flagstone' if '碎拼' in item['source_name'] else 'STONE-mineral-square'
        treatments[(group, item['role'], asset)].append(key)
    for (group, role, asset), keys in treatments.items():
        rules.append(dict(name='CAD 石材表现 '+asset, asset=asset, role=role, groups=[group], ids=keys,
                          display_repeat_m=2.4, opacity=.8, tone='CBCDC7', contrast=.6, mirror=False))


def fill_reviewed_gaps(cfg, geom, lines, sheet, region):
    rules = cfg.get('reviewed_paving_gaps', [])
    if not rules:
        return []
    site = unary_union([region(i['loops']) for i in geom['site']])
    fills = [region(i['loops']) for g in ('fields','parking','paving','landscape','planting','extra','court_base')
             for i in geom.get(g, [])]
    remaining = site.difference(unary_union(fills)).buffer(0)
    parts = [remaining] if remaining.geom_type == 'Polygon' else list(remaining.geoms)
    ppm = cfg['dpi']/25.4*1000/cfg['scale']
    edges = [LineString(p) for p in lines['YYY铺装']]
    index = STRtree(edges)
    records = []
    for rule in rules:
        seed = Point(sheet(rule['seed_px']))
        chosen = [p for p in parts if p.contains(seed)]
        if len(chosen) != 1 or not math.isclose(chosen[0].area/ppm**2, rule['area_m2'], abs_tol=1):
            raise ValueError('Reviewed paving gap changed: '+rule['id'])
        p = chosen[0]
        length = sum(edges[i].intersection(p).length for i in index.query(p))/ppm
        if length < rule['min_paving_line_m']:
            raise ValueError('Missing paving joint evidence: '+rule['id'])
        geom['fields'].append(dict(name=rule['id']+' '+rule['name'], color=rule['color'],
                                   loops=[list(p.exterior.coords)]+[list(r.coords) for r in p.interiors]))
        records.append(dict(id=rule['id'], area_m2=round(p.area/ppm**2, 2), paving_line_m=round(length, 2)))
        parts.remove(p)
    return records

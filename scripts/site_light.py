"""Unified global lighting, landscape drainage-slope topography, and canopy lawn shading."""
import hashlib
import math

import numpy as np
from PIL import Image, ImageChops, ImageColor, ImageDraw

from board_style import lawn_faces, surface_selection
from hardscape import FACILITIES
from landscape_elements import GROUND_OBSTACLES
from style_asset_cases import BUNDLE, INDEX, load as load_case_index
from trained_plan_assets import bbox, layer_record, local_mask, seamless_swatch_pixels


DEFAULT_SHADOW_RATIO = (-0.38, 0.54)
DEFAULT_ALTITUDE_DEG = 40.0
DEFAULT_DRAINAGE_SLOPE_PCT = 2.2
DEFAULT_CONTOUR_STEP_M = 0.25


def mask_for(items, exclusions, box):
    x, y, r, b = box
    mask = Image.new('L', (r-x,b-y))
    for group, value in ((items,255),(exclusions,0)):
        for item in group:
            l,t,rr,bb = bbox(item['loops'])
            area = max(l,x),max(t,y),min(rr,r),min(bb,b)
            if area[0] < area[2] and area[1] < area[3]:
                mask.paste(value,(area[0]-x,area[1]-y),local_mask(item['loops'],area))
    return mask


def effect_domains(cfg, geom):
    pres = cfg.get('presentation', {})
    contour = next((c for c in cfg.get('detail_linework',[]) if c['name']==pres.get('contour')), {})
    lawn_ids = set(contour.get('field_ids', ()))
    lawns = [o for o in geom.get('fields',[]) if o['name'].split()[0] in lawn_ids]
    excluded = [o for k in ('parking','paving','landscape','extra','activities','court_base','walls','wall_tops',
                             'hardscape_paving','rocks','planter_rims',*GROUND_OBSTACLES) for o in geom.get(k,[])]
    if cfg.get('paint', {}).get('source_case') or cfg.get('surface_finish'):
        excluded.extend(o for key in ('planting', 'management_building', 'restroom', 'pergola', 'sculpture')
                        for o in geom.get(key, []))
    if pres.get('use_lawn_overlay') or not lawn_ids or cfg.get('surface_finish'):
        lawns, barriers = lawn_faces(geom.get('fields', []), cfg['training']['surfaces'],
                                     pres.get('lawn_overlay', {}).get('exclude_fields', ()) if not cfg.get('surface_finish') else ())
        if not (cfg.get('paint', {}).get('source_case') or cfg.get('surface_finish')):
            excluded.extend(geom.get('planting', []))
        excluded.extend(barriers)
    water = geom.get('water_context', [])
    water_holes = geom.get('site', [])
    if cfg.get('surface_finish'):
        field_rules = [rule for rule in reversed(cfg['training']['surfaces']) if 'fields' in rule['groups']]
        pools = [face for face in geom.get('fields', []) if next((rule.get('palette_role') for rule in field_rules
                 if surface_selection(rule, face)), None) == 'water']
        water = [*water, *pools]
        water_holes = [*(() if pools else water_holes), *[obj for obj in excluded if obj not in pools], *lawns]
    focus_ids = set(pres.get('focus', {}).get('paving_ids', ()))
    plaza = [o for key in ('paving','activities') for o in geom.get(key,[]) if o['name'].split()[0] in focus_ids]
    return {'lawn':(lawns,excluded), 'water':(water,water_holes),
            'plaza':(plaza,[o for k in ('planting','extra','walls','wall_tops','planter_rims') for o in geom.get(k,[])])}


def focus_point(cfg, domains):
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    plaza = domains['plaza'][0]
    if not plaza:
        if cfg.get('presentation',{}).get('focus',{}).get('paving_ids'):
            raise ValueError('The primary plaza has no registered CAD paving.')
        return None
    point = unary_union([Polygon(o['loops'][0],o['loops'][1:]) for o in plaza]).centroid
    return point.x,point.y


def focus_weight(x, y, center, radius):
    if center is None:
        return 0.
    return np.exp(-.5*(((x-center[0])/radius)**2+((y-center[1])/(radius*.80))**2))


def byte_plane(values):
    return Image.fromarray(np.clip(np.rint(values),0,255).astype(np.uint8))


def contour_slopes(ridges, paths, origin, scale, ppm, light):
    """Smooth floating-point gradients. Byte-quantized blurred heights produce visible terraces."""
    from shapely import set_precision
    from shapely.geometry import LineString
    from shapely.ops import polygonize, unary_union
    x,y=origin; sx,sy=scale
    closed=Image.new('F',ridges.size)
    height=np.asarray(closed).copy()
    lines=[set_precision(LineString(p),.15) for p in paths if len(p)>=2]
    for polygon in polygonize(unary_union(lines)):
        if polygon.area<ppm**2*3:
            continue
        points=[((u-x)*sx,(v-y)*sy) for u,v in polygon.exterior.coords]
        tile=Image.new('1',ridges.size)
        ImageDraw.Draw(tile).polygon(points,fill=1)
        height+=np.asarray(tile)
    dy=np.fft.fftfreq(height.shape[0])[:,None]
    dx=np.fft.rfftfreq(height.shape[1])[None,:]
    freq=(dx**2+dy**2)*(-2*math.pi**2)
    ridge=np.asarray(ridges,dtype=np.float32)/255.
    # Closed nests give terraces a common inside. Open arcs contribute a small, broad wash.
    smooth=(np.fft.rfft2(height)*np.exp(freq*(4.8*ppm*sx)**2)
            +np.fft.rfft2(ridge)*np.exp(freq*(3.2*ppm*sx)**2)*.72)
    gradient=np.fft.irfft2(smooth*(-2j*math.pi)*(dx*light[0]+dy*light[1]),s=height.shape,axes=(0,1)).real
    return np.tanh(gradient*ppm*sx*5.0)


def resolve_global_light(cfg, trees=None):
    """Resolve one fixed directional sunlight vector shared by shadows, terrain, and lawns."""
    pres = cfg.get('presentation') or {}
    explicit = cfg.get('global_light') or pres.get('global_light') or {}
    fac_params = cfg.get('facility_shadows') or {}
    tree_preset = (cfg.get('training') or {}).get('shadow_preset') or {}

    altitude = float(explicit.get('altitude_deg', fac_params.get('light_altitude_deg', DEFAULT_ALTITUDE_DEG)))
    if not math.isfinite(altitude) or not 0 < altitude < 90:
        raise ValueError('Global light altitude_deg must be between 0 and 90 degrees')

    source = 'default'
    dx = dy = None
    if explicit.get('shadow_dir') is not None:
        dx, dy = [float(v) for v in explicit['shadow_dir'][:2]]
        source = 'config_global_light'
    elif explicit.get('shadow_offset_ratio') is not None:
        dx, dy = [float(v) for v in explicit['shadow_offset_ratio'][:2]]
        source = 'config_global_light'
    elif explicit.get('azimuth_deg') is not None:
        angle = math.radians(float(explicit['azimuth_deg']))
        dx, dy = -math.cos(angle), math.sin(angle)
        source = 'config_global_light'
    else:
        angles = {t['native_shadow']['angle'] for t in (trees or ()) if t.get('native_shadow')}
        if len(angles) == 1:
            angle = math.radians(next(iter(angles)))
            dx, dy = -math.cos(angle), math.sin(angle)
            source = 'native_tree_shadow'
        elif tree_preset.get('cast_offset_ratio'):
            dx, dy = [float(v) for v in tree_preset['cast_offset_ratio'][:2]]
            source = 'style_shadow_preset'
        else:
            dx, dy = DEFAULT_SHADOW_RATIO
            source = 'default'

    length = math.hypot(dx, dy)
    if not math.isfinite(length) or length <= 1e-9:
        raise ValueError('Global light direction needs a finite nonzero vector')
    sdx, sdy = dx / length, dy / length
    lx, ly = -sdx, -sdy
    # Photoshop dropShadow angle convention: CCW degrees from +X in screen coordinates (+Y down).
    azimuth_deg = math.degrees(math.atan2(-ly, lx)) % 360.0
    alt_rad = math.radians(altitude)
    cos_alt = math.cos(alt_rad)
    sun_vec_3d = [round(lx * cos_alt, 6), round(ly * cos_alt, 6), round(math.sin(alt_rad), 6)]
    return dict(
        shadow_dir=[round(sdx, 9), round(sdy, 9)],
        light_from=[round(lx, 9), round(ly, 9)],
        altitude_deg=round(altitude, 2),
        azimuth_deg=round(azimuth_deg, 2),
        sun_vec_3d=sun_vec_3d,
        source=source,
    )


def gaussian_blur_f32(arr, sigma):
    """Separable float32 Gaussian blur in pure NumPy without 8-bit quantization."""
    sigma = float(sigma)
    if sigma <= 0.15:
        return np.asarray(arr, dtype=np.float32).copy()
    data = np.asarray(arr, dtype=np.float32)
    radius = max(1, min(int(math.ceil(3.0 * sigma)), 96))
    xs = np.arange(-radius, radius + 1, dtype=np.float32)
    kernel = np.exp(-0.5 * (xs / sigma) ** 2)
    kernel /= float(kernel.sum())
    padded_x = np.pad(data, ((0, 0), (radius, radius)), mode='edge')
    tmp = np.zeros_like(data, dtype=np.float32)
    w = data.shape[1]
    for i, weight in enumerate(kernel):
        tmp += weight * padded_x[:, i:i + w]
    padded_y = np.pad(tmp, ((radius, radius), (0, 0)), mode='edge')
    out = np.zeros_like(data, dtype=np.float32)
    h = data.shape[0]
    for i, weight in enumerate(kernel):
        out += weight * padded_y[i:i + h, :]
    return out


def _sor_poisson(mask, init=None, iters=70, omega=1.76):
    """Red-black SOR solver for -laplacian(u) = 1 inside mask with u = 0 outside."""
    h, w = mask.shape
    u = np.zeros((h, w), dtype=np.float32) if init is None else np.where(mask, init.astype(np.float32), 0.0)
    if h < 3 or w < 3 or not np.any(mask):
        return u
    inner = mask[1:-1, 1:-1]
    if not np.any(inner):
        return u
    yy, xx = np.indices((h - 2, w - 2))
    red = inner & (((yy + xx) & 1) == 0)
    black = inner & (((yy + xx) & 1) == 1)
    has_red = bool(np.any(red))
    has_black = bool(np.any(black))
    one_minus_w = np.float32(1.0 - omega)
    quarter_w = np.float32(0.25 * omega)
    for _ in range(iters):
        if has_red:
            nbr = u[:-2, 1:-1] + u[2:, 1:-1] + u[1:-1, :-2] + u[1:-1, 2:] + 1.0
            u[1:-1, 1:-1][red] = one_minus_w * u[1:-1, 1:-1][red] + quarter_w * nbr[red]
        if has_black:
            nbr = u[:-2, 1:-1] + u[2:, 1:-1] + u[1:-1, :-2] + u[1:-1, 2:] + 1.0
            u[1:-1, 1:-1][black] = one_minus_w * u[1:-1, 1:-1][black] + quarter_w * nbr[black]
    return u


def solve_poisson_crown(mask):
    """Two-level multigrid Poisson dome producing crease-free turtleback drainage crowns."""
    mask = np.asarray(mask, dtype=bool)
    h, w = mask.shape
    if not np.any(mask):
        return np.zeros((h, w), dtype=np.float32)
    # Pad by 1px so boundary pixels touching the bbox edge still satisfy Dirichlet u=0.
    padded = np.pad(mask, 1, mode='constant', constant_values=False)
    ph, pw = padded.shape
    init = None
    if ph >= 24 and pw >= 24:
        ch, cw = max(8, ph // 2), max(8, pw // 2)
        coarse_mask = np.asarray(
            Image.fromarray(padded.astype(np.uint8) * 255, 'L').resize((cw, ch), Image.Resampling.BILINEAR)
        ) >= 128
        u_coarse = _sor_poisson(coarse_mask, iters=90, omega=1.78)
        up = np.asarray(
            Image.fromarray(u_coarse * 4.0, 'F').resize((pw, ph), Image.Resampling.BILINEAR),
            dtype=np.float32,
        )
        init = np.where(padded, np.maximum(up, 0.0), 0.0)
    u_fine = _sor_poisson(padded, init=init, iters=85 if init is not None else 110, omega=1.74)
    return u_fine[1:-1, 1:-1]


def _loops_to_shape(loops):
    from shapely import make_valid
    from shapely.geometry import Polygon
    if not loops:
        return Polygon()
    shape = make_valid(Polygon(loops[0]))
    for hole in loops[1:]:
        shape = shape.symmetric_difference(make_valid(Polygon(hole)))
    return make_valid(shape).buffer(0)


def _exterior_drainage_loops(loops):
    """Use outer parcel shells (and major paved courtyard holes) for drainage grading."""
    from shapely import make_valid
    from shapely.geometry import Polygon
    if not loops:
        return []
    outer = make_valid(Polygon(loops[0]))
    outer_area = max(outer.area, 1.0)
    kept = [loops[0]]
    for ring in loops[1:]:
        hole = make_valid(Polygon(ring))
        # Keep large internal courtyards/roads as drainage edges; ignore small point-like pads.
        if hole.area >= outer_area * 0.06:
            kept.append(ring)
    return kept


def _snap_contour_lines(lines, boundary, snap_px):
    """Snap tiny drafting gaps between contour endpoints and parcel boundary for clean polygonization."""
    from shapely.geometry import LineString, Point
    from shapely.ops import nearest_points

    if not lines:
        return []
    snapped = [list(line.coords) for line in lines if len(line.coords) >= 2]
    endpoints = []
    for idx, coords in enumerate(snapped):
        if math.hypot(coords[0][0] - coords[-1][0], coords[0][1] - coords[-1][1]) <= snap_px:
            coords[-1] = coords[0]
            continue
        endpoints.append((idx, 0, Point(coords[0])))
        endpoints.append((idx, -1, Point(coords[-1])))
    used = set()
    for a in range(len(endpoints)):
        idx_a, end_a, pt_a = endpoints[a]
        if (idx_a, end_a) in used:
            continue
        best_dist = snap_px
        best_target = None
        if boundary is not None and not boundary.is_empty:
            _, b_pt = nearest_points(pt_a, boundary)
            d_b = pt_a.distance(b_pt)
            if d_b <= best_dist:
                best_dist = d_b
                best_target = ('boundary', (b_pt.x, b_pt.y))
        for b in range(a + 1, len(endpoints)):
            idx_b, end_b, pt_b = endpoints[b]
            if idx_b == idx_a or (idx_b, end_b) in used:
                continue
            d_ab = pt_a.distance(pt_b)
            if d_ab < best_dist:
                best_dist = d_ab
                best_target = ('endpoint', b, idx_b, end_b, pt_b)
        if best_target is None:
            continue
        if best_target[0] == 'boundary':
            pt_xy = best_target[1]
            if end_a == 0:
                snapped[idx_a].insert(0, pt_xy)
            else:
                snapped[idx_a].append(pt_xy)
            used.add((idx_a, end_a))
        else:
            _, _, idx_b, end_b, pt_b = best_target
            mid = ((pt_a.x + pt_b.x) * 0.5, (pt_a.y + pt_b.y) * 0.5)
            snapped[idx_a][end_a] = mid
            snapped[idx_b][end_b] = mid
            used.add((idx_a, end_a))
            used.add((idx_b, end_b))
    return [LineString(coords) for coords in snapped if len(coords) >= 2]


def _contour_mound_height(parcel_shape, parcel_contours, crown_grid, x0, y0, sx, sy,
                          cell_m, ppm, step_m=DEFAULT_CONTOUR_STEP_M, max_slope_pct=5.5):
    """Reconstruct smooth CAD micro-topography from projected contour polylines inside one parcel."""
    from shapely import set_precision
    from shapely.geometry import LineString
    from shapely.ops import polygonize, unary_union

    h, w = crown_grid.shape
    if not parcel_contours or parcel_shape.is_empty:
        return np.zeros((h, w), dtype=np.float32), 0
    clipped_lines = []
    expanded = parcel_shape.buffer(0.6 * ppm)
    for path in parcel_contours:
        if len(path) < 2:
            continue
        line = LineString(path)
        if not line.intersects(expanded):
            continue
        inter = line.intersection(parcel_shape)
        parts = [inter] if inter.geom_type == 'LineString' else getattr(inter, 'geoms', ())
        for part in parts:
            if part.geom_type == 'LineString' and part.length >= 0.8 * ppm:
                clipped_lines.append(part)
    if not clipped_lines:
        return np.zeros((h, w), dtype=np.float32), 0

    snapped = _snap_contour_lines(clipped_lines, parcel_shape.boundary, snap_px=2.4 * ppm)
    network = unary_union([set_precision(parcel_shape.boundary, 0.2)]
                          + [set_precision(line, 0.2) for line in snapped])
    raw_cells = [poly for poly in polygonize(network)
                 if poly.area >= (0.4 * ppm) ** 2 and parcel_shape.contains(poly.representative_point())]
    if len(raw_cells) < 2:
        return np.zeros((h, w), dtype=np.float32), 0

    cell_masks = []
    cell_crown = []
    touches_outer = []
    outer_buf = parcel_shape.boundary.buffer(0.45 * ppm)
    for poly in raw_cells:
        im = Image.new('L', (w, h), 0)
        pts = [((px - x0) * sx, (py - y0) * sy) for px, py in poly.exterior.coords]
        ImageDraw.Draw(im).polygon(pts, fill=255)
        for ring in poly.interiors:
            hpts = [((px - x0) * sx, (py - y0) * sy) for px, py in ring.coords]
            ImageDraw.Draw(im).polygon(hpts, fill=0)
        cm = np.asarray(im) > 127
        cell_masks.append(cm)
        cell_crown.append(float(crown_grid[cm].mean()) if np.any(cm) else 0.0)
        touches_outer.append(bool(poly.boundary.intersection(outer_buf).length >= 0.6 * ppm))

    n = len(raw_cells)
    rows_a = []
    rows_b = []
    # Anchor boundary-touching cells gently near zero so interior mounds rise upward.
    for i in range(n):
        if touches_outer[i]:
            row = np.zeros(n, dtype=np.float64)
            row[i] = 0.65
            rows_a.append(row)
            rows_b.append(0.0)
    if not rows_a:
        base_idx = int(np.argmin(cell_crown))
        row = np.zeros(n, dtype=np.float64)
        row[base_idx] = 1.0
        rows_a.append(row)
        rows_b.append(0.0)

    edge_count = 0
    for i in range(n):
        pi = raw_cells[i]
        for j in range(i + 1, n):
            pj = raw_cells[j]
            if not pi.intersects(pj):
                continue
            shared = pi.boundary.intersection(pj.boundary)
            if shared.length < 0.5 * ppm:
                continue
            # Determine uphill cell: strictly enclosed / non-boundary cell is uphill;
            # otherwise higher drainage crown (tie-broken by smaller enclosed area).
            if touches_outer[i] != touches_outer[j]:
                up, down = (j, i) if touches_outer[i] else (i, j)
            elif abs(cell_crown[i] - cell_crown[j]) > 1e-4:
                up, down = (i, j) if cell_crown[i] > cell_crown[j] else (j, i)
            else:
                up, down = (i, j) if pi.area < pj.area else (j, i)
            weight = math.sqrt(min(shared.length / max(ppm, 1e-6), 40.0))
            row = np.zeros(n, dtype=np.float64)
            row[up] = weight
            row[down] = -weight
            rows_a.append(row)
            rows_b.append(weight * step_m)
            edge_count += 1

    if edge_count == 0:
        return np.zeros((h, w), dtype=np.float32), 0
    levels, *_ = np.linalg.lstsq(np.asarray(rows_a), np.asarray(rows_b), rcond=None)
    levels = np.maximum(levels - float(levels.min()), 0.0)

    terrace = np.zeros((h, w), dtype=np.float32)
    for cm, z_val in zip(cell_masks, levels):
        terrace[cm] = float(z_val)

    sigma_px = max(1.4, min(6.0, 2.3 / max(cell_m, 1e-4)))
    smooth = gaussian_blur_f32(terrace, sigma_px)
    # Cap mound gradient so dense contours in narrow belts stay natural and painterly.
    gy, gx = np.gradient(smooth, cell_m)
    grad = np.hypot(gx, gy)
    parcel_mask = crown_grid > 0
    if np.any(parcel_mask):
        g90 = float(np.percentile(grad[parcel_mask], 90))
        max_slope = max_slope_pct / 100.0
        if g90 > max_slope and g90 > 1e-6:
            smooth *= float(max_slope / g90)
    smooth = np.where(parcel_mask, np.maximum(smooth, 0.0), 0.0)
    # Smoothly taper contour relief toward parcel curb so mounds meet paths cleanly.
    crown_norm = crown_grid / max(float(crown_grid.max()), 1e-6)
    edge_taper = np.clip(crown_norm * 5.0, 0.0, 1.0)
    return smooth * edge_taper, int(round(float(levels.max()) / max(step_m, 1e-6))) + 1


def _measured_contour_height(parcel_mask, parcel_shape, measured_contours, x0, y0, sx, sy, cell_m, ppm):
    """Interpolate measured z_m contours inside one parcel via blurred harmonic smoothing."""
    from shapely.geometry import LineString
    h, w = parcel_mask.shape
    if not measured_contours or parcel_shape.is_empty:
        return None, 0
    z_sum = np.zeros((h, w), dtype=np.float32)
    z_cnt = np.zeros((h, w), dtype=np.float32)
    used = 0
    for z_m, pts in measured_contours:
        if len(pts) < 2:
            continue
        line = LineString(pts)
        if not line.intersects(parcel_shape):
            continue
        im = Image.new('L', (w, h), 0)
        scaled = [((px - x0) * sx, (py - y0) * sy) for px, py in pts]
        ImageDraw.Draw(im).line(scaled, fill=255, width=1)
        hit = (np.asarray(im) > 0) & parcel_mask
        if np.any(hit):
            z_sum[hit] += float(z_m)
            z_cnt[hit] += 1.0
            used += 1
    if used < 2:
        return None, 0
    known = z_cnt > 0
    z_known = np.where(known, z_sum / np.maximum(z_cnt, 1.0), 0.0)
    base = float(np.median(z_known[known]))
    z_rel = np.where(known, z_known - base, 0.0)
    sigma_px = max(2.0, min(14.0, 4.5 / max(cell_m, 1e-4)))
    num = gaussian_blur_f32(z_rel, sigma_px)
    den = gaussian_blur_f32(known.astype(np.float32), sigma_px)
    field = np.where(parcel_mask & (den > 1e-4), num / np.maximum(den, 1e-4), 0.0)
    field = np.where(parcel_mask, field - float(field[parcel_mask].min()), 0.0)
    return field.astype(np.float32), used


def build_lawn_terrain_field(cfg, geom, domains, contour_paths, global_light, measured_contours=None):
    """Build per-parcel landscape drainage-slope & micro-topography elevation and hillshade fields."""
    frame = cfg['map_frame']
    x0, y0, x1, y1 = frame
    fw, fh = x1 - x0, y1 - y0
    ppm = cfg['dpi'] / 25.4 * 1000.0 / cfg['scale']
    # Choose ~1.65 px/m working grid clamped to [240, 760] on longest side for fast smooth numerics.
    target_long = max(240, min(760, round(max(fw, fh) * (1.65 / max(ppm, 1e-3)))))
    scale = min(1.0, target_long / max(fw, fh, 1))
    gw = max(24, round(fw * scale))
    gh = max(24, round(fh * scale))
    sx, sy = gw / fw, gh / fh
    cell_m = 1.0 / max(ppm * ((sx + sy) * 0.5), 1e-6)

    pres = cfg.get('presentation') or {}
    gl_cfg = cfg.get('global_light') or pres.get('global_light') or {}
    drainage_slope_pct = float(gl_cfg.get('drainage_slope_pct', DEFAULT_DRAINAGE_SLOPE_PCT))
    contour_step_m = float(gl_cfg.get('contour_step_m', DEFAULT_CONTOUR_STEP_M))
    max_contour_slope_pct = float(gl_cfg.get('max_contour_slope_pct', 5.5))
    max_drain_relief_m = float(gl_cfg.get('max_drain_relief_m', 0.62))

    # Precompute gentle waterfront drainage tilt if planning water borders the site.
    water_tilt = None
    water_items = geom.get('water_context') or []
    if water_items:
        wmask = mask_for(water_items, [], frame).resize((gw, gh), Image.Resampling.BILINEAR)
        wf = (np.asarray(wmask, dtype=np.float32) > 96).astype(np.float32)
        if np.any(wf):
            water_prox = gaussian_blur_f32(wf, max(3.0, min(32.0, 18.0 / max(cell_m, 1e-4))))
            water_tilt = -0.22 * water_prox

    lawns, _ = domains['lawn']
    lx, ly = global_light['light_from']
    height_m = np.zeros((gh, gw), dtype=np.float32)
    slope_sig = np.zeros((gh, gw), dtype=np.float32)
    parcel_stats = []

    for parcel in lawns:
        drain_loops = _exterior_drainage_loops(parcel['loops'])
        if not drain_loops:
            continue
        im = Image.new('L', (gw, gh), 0)
        for ring_ix, ring in enumerate(drain_loops):
            pts = [((px - x0) * sx, (py - y0) * sy) for px, py in ring]
            ImageDraw.Draw(im).polygon(pts, fill=255 if ring_ix == 0 else 0)
        pmask = np.asarray(im) > 127
        if int(np.count_nonzero(pmask)) < 6:
            continue
        ys, xs = np.nonzero(pmask)
        py0, py1 = max(0, int(ys.min()) - 1), min(gh, int(ys.max()) + 2)
        px0, px1 = max(0, int(xs.min()) - 1), min(gw, int(xs.max()) + 2)
        sub_mask = pmask[py0:py1, px0:px1]
        u = solve_poisson_crown(sub_mask)
        # For a strip of width W, -laplacian(u)=1 has peak (W/2)^2 / 2; damp very narrow strips.
        est_width_m = 2.0 * math.sqrt(max(float(u.max()) * 2.0, 0.0)) * cell_m
        width_damp = float(np.clip((est_width_m - 1.2) / 3.3, 0.24, 1.0))
        # Calibrate drainage crown so 80th-percentile gradient equals target drainage_slope_pct.
        gy_u, gx_u = np.gradient(u, cell_m)
        grad_u = np.hypot(gx_u, gy_u)
        inside_u = grad_u[sub_mask]
        g80 = float(np.percentile(inside_u, 80)) if inside_u.size else 0.0
        if g80 > 1e-6:
            z_drain = u * ((drainage_slope_pct / 100.0) / g80)
        else:
            z_drain = np.zeros_like(u)
        z_drain = z_drain * width_damp
        z_drain_max = float(z_drain.max())
        if z_drain_max > max_drain_relief_m:
            z_drain *= (max_drain_relief_m / z_drain_max)
        if water_tilt is not None:
            wt = water_tilt[py0:py1, px0:px1]
            z_drain = np.where(sub_mask, z_drain + (wt - float(wt[sub_mask].min())), 0.0)

        parcel_shape = _loops_to_shape(drain_loops)
        terrain_basis = 'drainage_crown_slope'
        contour_levels = 0
        z_extra = np.zeros_like(z_drain)

        sub_x0 = x0 + px0 / sx
        sub_y0 = y0 + py0 / sy
        if measured_contours:
            meas_z, meas_cnt = _measured_contour_height(
                sub_mask, parcel_shape, measured_contours, sub_x0, sub_y0, sx, sy, cell_m, ppm
            )
            if meas_z is not None:
                z_extra = meas_z
                contour_levels = meas_cnt
                terrain_basis = 'measured_elevations+drainage_slope'
        if contour_levels == 0 and contour_paths:
            c_z, c_lvls = _contour_mound_height(
                parcel_shape, contour_paths, z_drain, sub_x0, sub_y0, sx, sy,
                cell_m, ppm, step_m=contour_step_m, max_slope_pct=max_contour_slope_pct,
            )
            if c_lvls > 0 and float(c_z.max()) > 1e-4:
                z_extra = c_z
                contour_levels = c_lvls
                terrain_basis = 'cad_contours+drainage_slope'

        z_sub = np.where(sub_mask, z_drain + z_extra, 0.0)
        # Masked low-pass smoothing removes coarse-grid edge stair-stepping while keeping slope true.
        m_f = sub_mask.astype(np.float32)
        m_blur = gaussian_blur_f32(m_f, 1.05)
        z_smooth = np.where(
            sub_mask & (m_blur > 1e-4),
            gaussian_blur_f32(z_sub, 1.05) / np.maximum(m_blur, 1e-4),
            0.0,
        )
        # Interior-clamped finite differences prevent artificial cliff spikes at parcel edges.
        pad_z = np.pad(z_smooth, 1, mode='edge')
        pad_m = np.pad(sub_mask, 1, mode='constant', constant_values=False)
        z_left = np.where(pad_m[1:-1, :-2], pad_z[1:-1, :-2], z_smooth * 0.65)
        z_right = np.where(pad_m[1:-1, 2:], pad_z[1:-1, 2:], z_smooth * 0.65)
        z_up = np.where(pad_m[:-2, 1:-1], pad_z[:-2, 1:-1], z_smooth * 0.65)
        z_down = np.where(pad_m[2:, 1:-1], pad_z[2:, 1:-1], z_smooth * 0.65)
        dz_dx = (z_right - z_left) / (2.0 * cell_m)
        dz_dy = (z_down - z_up) / (2.0 * cell_m)
        proj_slope = (-dz_dx) * lx + (-dz_dy) * ly
        sig_sub = np.tanh(proj_slope * 13.5).astype(np.float32)

        height_m[py0:py1, px0:px1] = np.where(sub_mask, z_sub, height_m[py0:py1, px0:px1])
        slope_sig[py0:py1, px0:px1] = np.where(sub_mask, sig_sub, slope_sig[py0:py1, px0:px1])

        in_sig = sig_sub[sub_mask]
        in_grad = np.hypot(dz_dx[sub_mask], dz_dy[sub_mask])
        parcel_id = parcel['name'].split()[0]
        parcel_stats.append(dict(
            id=parcel_id,
            name=parcel['name'],
            terrain_basis=terrain_basis,
            drainage_slope_pct=round(float(np.median(in_grad)) * 100.0, 2) if in_grad.size else 0.0,
            p80_slope_pct=round(float(np.percentile(in_grad, 80)) * 100.0, 2) if in_grad.size else 0.0,
            contour_levels=contour_levels,
            max_relief_m=round(float(z_sub[sub_mask].max()), 3),
            sunlit_fraction=round(float(np.mean(in_sig > 0.04)), 3) if in_sig.size else 0.0,
            shaded_fraction=round(float(np.mean(in_sig < -0.04)), 3) if in_sig.size else 0.0,
        ))

    return dict(
        height_m=height_m,
        slope_sig=slope_sig,
        grid_size=(gw, gh),
        scale=(sx, sy),
        cell_m=cell_m,
        drainage_slope_pct=drainage_slope_pct,
        parcel_stats=parcel_stats,
    )


def _organic_variation_field(shape, cell_m, seed=20261211):
    """Deterministic low-frequency painterly modulation to break sterile Gaussian symmetry."""
    gh, gw = shape
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal((gh, gw)).astype(np.float32)
    fine = gaussian_blur_f32(noise, max(1.6, min(14.0, 5.5 / max(cell_m, 1e-4))))
    broad = gaussian_blur_f32(noise, max(3.5, min(28.0, 15.0 / max(cell_m, 1e-4))))
    mix = 0.55 * fine + 0.45 * broad
    std = float(mix.std())
    if std > 1e-6:
        mix = mix / std
    return np.clip(1.0 + 0.16 * mix, 0.72, 1.28).astype(np.float32)


def build_canopy_light_field(cfg, geom, trees, global_light, grid_size):
    """Build natural grove-aware leeward canopy and shrub shade fields without isolated filter halos."""
    frame = cfg['map_frame']
    x0, y0, x1, y1 = frame
    gw, gh = grid_size
    sx = gw / max(x1 - x0, 1)
    sy = gh / max(y1 - y0, 1)
    ppm = cfg['dpi'] / 25.4 * 1000.0 / cfg['scale']
    cell_m = 1.0 / max(ppm * ((sx + sy) * 0.5), 1e-6)

    sdx, sdy = global_light['shadow_dir']
    alt_deg = float(global_light['altitude_deg'])
    # Reach scales physically with cot(altitude_deg), normalized around 40 deg.
    reach_scale = max(0.65, min(1.85, (1.0 / math.tan(math.radians(alt_deg))) / (1.0 / math.tan(math.radians(40.0)))))

    raw_soft = np.zeros((gh, gw), dtype=np.float32)
    raw_core = np.zeros((gh, gw), dtype=np.float32)

    shrubs = geom.get('planting') or []
    shrub_prox = None
    sf = None
    if shrubs:
        smask = mask_for(shrubs, [], frame).resize((gw, gh), Image.Resampling.BILINEAR)
        sf = (np.asarray(smask, dtype=np.float32) > 96).astype(np.float32)
        if np.any(sf):
            shrub_prox = gaussian_blur_f32(sf, max(1.5, min(16.0, 4.0 / max(cell_m, 1e-4))))

    tree_nodes = []
    for tree in trees or ():
        cx_s, cy_s = tree['center']
        gx = (cx_s - x0) * sx
        gy = (cy_s - y0) * sy
        r_px = tree['r'] * tree.get('symbol_scale', 1.0) * ((sx + sy) * 0.5)
        if r_px < 0.4:
            continue
        weight = float(tree.get('layer_opacity', 255)) / 255.0
        tree_nodes.append((gx, gy, r_px, weight))

    # Measure local canopy enclosure so isolated trees stay crisp while groves form cohesive shade bands.
    enclosures = []
    extra_reach = 2.4 / max(cell_m, 1e-4)
    for i, (gxi, gyi, ri, _) in enumerate(tree_nodes):
        density = 0.0
        for j, (gxj, gyj, rj, wj) in enumerate(tree_nodes):
            if i == j:
                continue
            dist = math.hypot(gxi - gxj, gyi - gyj)
            pair_reach = 1.85 * (ri + rj) + extra_reach
            if dist < pair_reach * 2.4:
                density += math.exp(-0.5 * (dist / pair_reach) ** 2) * min(1.35, rj / max(ri, 0.5)) * wj
        if shrub_prox is not None:
            ix = max(0, min(gw - 1, int(round(gxi))))
            iy = max(0, min(gh - 1, int(round(gyi))))
            density += 1.05 * float(shrub_prox[iy, ix])
        raw_enc = 1.0 - math.exp(-0.78 * density)
        enclosures.append(max(0.0, (raw_enc - 0.22) / 0.78))

    for (gx, gy, r_px, weight), enc in zip(tree_nodes, enclosures):
        reach = r_px * (1.4 + 2.2 * enc) * reach_scale
        bx0 = max(0, int(math.floor(gx - reach)))
        bx1 = min(gw, int(math.ceil(gx + reach)) + 1)
        by0 = max(0, int(math.floor(gy - reach)))
        by1 = min(gh, int(math.ceil(gy + reach)) + 1)
        if bx0 >= bx1 or by0 >= by1:
            continue
        xx = np.arange(bx0, bx1, dtype=np.float32)[None, :] - gx
        yy = np.arange(by0, by1, dtype=np.float32)[:, None] - gy
        along = xx * sdx + yy * sdy
        perp = -xx * sdy + yy * sdx

        # Compact drip-line shade for isolated trees; smoothly merges into woodland shade inside groves.
        core_off = (0.36 + 0.42 * enc) * r_px * reach_scale
        a_core = along - core_off
        sig_core_a = np.where(
            a_core >= 0.0,
            (0.46 + 0.68 * enc) * r_px * reach_scale,
            (0.36 + 0.22 * enc) * r_px,
        )
        sig_core_p = (0.44 + 0.40 * enc) * r_px
        windward_gate = np.clip((along + 0.22 * r_px) / max(0.42 * r_px, 1e-4), 0.0, 1.0)
        core_plume = np.exp(-0.5 * ((a_core / np.maximum(sig_core_a, 1e-4)) ** 2
                                    + (perp / max(sig_core_p, 1e-4)) ** 2)) * windward_gate
        core_amp = (0.10 + 0.74 * enc) * weight
        raw_core[by0:by1, bx0:bx1] += core_amp * core_plume

        # Broad understory turf-transition band appears mainly across groves, alleys, and shrub edges.
        soft_off = (0.44 + 0.76 * enc) * r_px * reach_scale
        a_soft = along - soft_off
        sig_soft_a = np.where(
            a_soft >= 0.0,
            (0.52 + 1.08 * enc) * r_px * reach_scale,
            (0.40 + 0.30 * enc) * r_px,
        )
        sig_soft_p = (0.48 + 0.66 * enc) * r_px
        soft_gate = np.clip((along + 0.28 * r_px) / max(0.48 * r_px, 1e-4), 0.0, 1.0)
        soft_plume = np.exp(-0.5 * ((a_soft / np.maximum(sig_soft_a, 1e-4)) ** 2
                                    + (perp / max(sig_soft_p, 1e-4)) ** 2)) * soft_gate
        soft_amp = (0.06 + 0.80 * enc) * weight
        raw_soft[by0:by1, bx0:bx1] += soft_amp * soft_plume

    # Tight directional leeward grounding from organic shrub/planting masses onto adjacent lawn edges.
    if sf is not None and np.any(sf):
        shrub_acc = np.zeros_like(sf)
        for step_m, w_step in ((0.55, 0.36), (1.35, 0.24)):
            shift_x = int(round(sdx * step_m * reach_scale / max(cell_m, 1e-4)))
            shift_y = int(round(sdy * step_m * reach_scale / max(cell_m, 1e-4)))
            shifted = np.roll(np.roll(sf, shift_y, axis=0), shift_x, axis=1)
            if shift_y > 0:
                shifted[:shift_y, :] = 0.0
            elif shift_y < 0:
                shifted[shift_y:, :] = 0.0
            if shift_x > 0:
                shifted[:, :shift_x] = 0.0
            elif shift_x < 0:
                shifted[:, shift_x:] = 0.0
            shrub_acc += w_step * shifted
        shrub_blur = gaussian_blur_f32(shrub_acc, max(0.75, 0.85 / max(cell_m, 1e-4)))
        raw_soft += shrub_blur * 0.58
        raw_core += shrub_blur * 0.30

    # Landscape walls get tight leeward grounding; buildings/pergolas use their own crisp vector shadows.
    walls = geom.get('walls') or []
    if walls:
        wmask = mask_for(walls, [], frame).resize((gw, gh), Image.Resampling.BILINEAR)
        of = (np.asarray(wmask, dtype=np.float32) > 96).astype(np.float32)
        if np.any(of):
            occ_acc = np.zeros_like(of)
            for step_m, w_step in ((0.6, 0.30), (1.3, 0.18)):
                shift_x = int(round(sdx * step_m * reach_scale / max(cell_m, 1e-4)))
                shift_y = int(round(sdy * step_m * reach_scale / max(cell_m, 1e-4)))
                shifted = np.roll(np.roll(of, shift_y, axis=0), shift_x, axis=1)
                if shift_y > 0:
                    shifted[:shift_y, :] = 0.0
                elif shift_y < 0:
                    shifted[shift_y:, :] = 0.0
                if shift_x > 0:
                    shifted[:, :shift_x] = 0.0
                elif shift_x < 0:
                    shifted[:, shift_x:] = 0.0
                occ_acc += w_step * shifted
            occ_blur = gaussian_blur_f32(occ_acc, max(0.65, 0.65 / max(cell_m, 1e-4)))
            raw_soft += occ_blur * 0.36
            raw_core += occ_blur * 0.20

    organic = _organic_variation_field((gh, gw), cell_m)
    canopy_soft = (1.0 - np.exp(-raw_soft * organic)).astype(np.float32)
    canopy_core = (1.0 - np.exp(-raw_core * (0.90 + 0.10 * organic))).astype(np.float32)
    return canopy_soft, canopy_core


def _mix_hex(first, second, weight):
    a = ImageColor.getrgb('#' + first.lstrip('#'))
    b = ImageColor.getrgb('#' + second.lstrip('#'))
    return ''.join(f'{round(u + (v - u) * weight):02X}' for u, v in zip(a, b))


def _style_lawn_light_palette(cfg):
    """Choose style-faithful botanical shade and sunlit tints plus layer opacity calibration."""
    paint = cfg.get('paint') or {}
    colors = paint.get('colors') or {}
    dark = bool(paint.get('dark'))
    mode = paint.get('brush_medium') or paint.get('medium') or 'photorealistic_textured'
    original_turf = bool((cfg.get('training') or {}).get('original_case_turf'))
    gain = {
        'minimalist_matte_paper': 0.58,
        'watercolor_soft_wash': 0.78,
        'flat_vector_clean': 0.38,
        'celadon_ink_wash': 0.72,
        'collage_graphic': 0.55,
        'topographic_textured': 1.15,
        'nightscape_luminous': 0.72,
    }.get(mode, 1.0)

    gain = (cfg.get('surface_finish') or {}).get('canopy', gain)
    if original_turf and not dark:
        selection = (cfg.get('training') or {}).get('asset_selection') or {}
        case_id = selection.get('id', '')
        case_info = load_case_index(INDEX)['cases'].get(case_id, {}) if case_id else {}
        deep_swatch = (case_info.get('turf') or {}).get('deep_shade') or {}
        swatch_op = float(deep_swatch.get('opacity', 1.0))
        if cfg.get('surface_finish'):
            tones = cfg['surface_finish']['targets']
            canopy_hex = _mix_hex(tones['deep_shade'], '1E3424', .45)
            back_hex = tones['shade']
            sunlit_hex = _mix_hex(tones['lawn'], 'F9F6D5', .45)
        elif case_id == '600-1000/one':
            # Calibrated to CASE ONE measured lawn harmony (#6E8930 .. #B6C363), letting original turf lead.
            canopy_hex = '4E6420'
            back_hex = '6A822A'
            sunlit_hex = 'E4EE9C'
        else:
            lawn_hex = (colors.get('lawn') or cfg.get('sites') or 'A5B165').lstrip('#')
            plant_hex = (colors.get('planting') or cfg.get('planting') or '567047').lstrip('#')
            canopy_hex = _mix_hex(plant_hex, '243418', 0.36)
            back_hex = _mix_hex(plant_hex, lawn_hex, 0.30)
            sunlit_hex = _mix_hex(lawn_hex, 'F2F6C8', 0.46)
        deep_scale = 0.35 + 0.65 * max(0.25, min(1.0, swatch_op))
        return dict(
            canopy_hex=canopy_hex,
            back_hex=back_hex,
            sunlit_hex=sunlit_hex,
            deep_turf_opacity=int(round(min(235, 212 * gain * deep_scale))),
            canopy_opacity=int(round(min(185, 112 * gain))),
            back_opacity=int(round(min(185, 118 * gain))),
            sunlit_opacity=int(round(min(155, 84 * gain))),
        )
    if dark:
        return dict(
            canopy_hex='0E1B1E',
            back_hex='17272B',
            sunlit_hex='5A7B6D',
            deep_turf_opacity=int(round(min(220, 165 * gain))),
            canopy_opacity=int(round(min(190, 122 * gain))),
            back_opacity=int(round(min(175, 108 * gain))),
            sunlit_opacity=int(round(min(140, 72 * gain))),
        )
    lawn_hex = (colors.get('lawn') or cfg.get('sites') or 'A5B165').lstrip('#')
    plant_hex = (colors.get('planting') or cfg.get('planting') or '567047').lstrip('#')
    canopy_hex = _mix_hex(plant_hex, '2E3E1A', 0.42)
    back_hex = _mix_hex(plant_hex, lawn_hex, 0.28)
    sunlit_hex = _mix_hex(lawn_hex, 'F0F3B8', 0.52)
    return dict(
        canopy_hex=canopy_hex,
        back_hex=back_hex,
        sunlit_hex=sunlit_hex,
        deep_turf_opacity=int(round(min(230, 196 * gain))),
        canopy_opacity=int(round(min(185, 108 * gain))),
        back_opacity=int(round(min(180, 112 * gain))),
        sunlit_opacity=int(round(min(150, 78 * gain))),
    )


def _upsample_alpha(field, size, lawn_mask):
    """Resize float [0, 1] spatial mask to map frame and clip strictly inside lawn_mask."""
    raw = Image.fromarray(np.clip(np.rint(field * 255.0), 0, 255).astype(np.uint8), 'L')
    up = raw.resize(size, Image.Resampling.BICUBIC)
    return ImageChops.multiply(up, lawn_mask)


def build_global_lawn_lighting(cfg, geom, domains, trees, contour_paths, library, out,
                               global_light, measured_contours=None):
    """Build editable Photoshop global lawn lighting layers (deep turf, canopy shade, terrain slopes)."""
    lawns, exclusions = domains['lawn']
    if not lawns:
        return [], {}
    frame = cfg['map_frame']
    size = (frame[2] - frame[0], frame[3] - frame[1])
    ppm = cfg['dpi'] / 25.4 * 1000.0 / cfg['scale']
    lawn_mask = mask_for(lawns, exclusions, frame)
    if lawn_mask.getbbox() is None:
        return [], {}

    terrain = build_lawn_terrain_field(
        cfg, geom, domains, contour_paths, global_light, measured_contours=measured_contours
    )
    canopy_soft, canopy_core = build_canopy_light_field(cfg, geom, trees, global_light, terrain['grid_size'])
    slope_sig = terrain['slope_sig']
    palette = _style_lawn_light_palette(cfg)

    rows = []
    # Layer 1: Authentic preset deep_shade turf smoothly blended into canopy shade pockets.
    selection = (cfg.get('training') or {}).get('asset_selection') or {}
    case_info = load_case_index(INDEX)['cases'].get(selection.get('id', ''), {}) if selection.get('id') else {}
    deep_turf = (case_info.get('turf') or {}).get('deep_shade')
    finish = cfg.get('surface_finish') or {}
    if deep_turf and 'site_base' not in (cfg.get('paint') or {}).get('locked_roles', []):
        tile_id = deep_turf['tile']
        tile_meta = (library.get('materials') or {}).get(tile_id) or load_case_index(INDEX)['tiles'].get(tile_id)
        tile_path = tile_meta['path'] if tile_meta and 'path' in tile_meta else str(BUNDLE / tile_meta['file'])
        slope_back = np.clip(-slope_sig, 0.0, 1.0)
        soft_field = np.clip((canopy_soft * 0.94 + slope_back * 0.24 - 0.04) / 0.96, 0.0, 1.0) ** 0.95
        deep_alpha = _upsample_alpha(soft_field, size, lawn_mask)
        if deep_alpha.getbbox() is not None:
            with Image.open(tile_path) as raw:
                swatch = raw.convert('RGB')
                tw = max(8, round(ppm * float(deep_turf.get('repeat_m', 19.0))))
                th = max(8, round(tw * swatch.height / swatch.width))
                seed = int.from_bytes(hashlib.sha256((tile_id + ':global_canopy').encode()).digest()[:4], 'big')
                anchor_x, anchor_y = finish.get('anchor_px', (0, 0))
                registered = (frame[0]-anchor_x, frame[1]-anchor_y, frame[2]-anchor_x, frame[3]-anchor_y)
                rgb = seamless_swatch_pixels(swatch, registered, (tw, th), seed)
            layer_im = Image.fromarray(rgb, 'RGB').convert('RGBA')
            layer_im.putalpha(deep_alpha)
            row = layer_record(layer_im, frame, out / 'global-light-deep-turf.png', '草坪原板 · 林荫深色过渡')
            row.update(domain='lawn', blend_mode='normal', layer_opacity=palette['deep_turf_opacity'],
                       global_light_layer=True, role='canopy_deep_turf', source_tile=tile_id)
            rows.append(row)

    # Layer 2: Directional vegetation / shrub / facility deep olive shade (Multiply).
    back_boost = np.clip(-slope_sig, 0.0, 1.0) * canopy_soft * 0.28
    canopy_field = np.clip(canopy_core * 0.90 + back_boost, 0.0, 1.0)
    canopy_alpha = _upsample_alpha(canopy_field, size, lawn_mask)
    if canopy_alpha.getbbox() is not None and palette['canopy_opacity'] > 0:
        im = Image.new('RGBA', size, '#' + palette['canopy_hex'])
        im.putalpha(canopy_alpha)
        row = layer_record(im, frame, out / 'global-light-canopy-shade.png', '全局光影 · 植被深荫重色')
        row.update(domain='lawn', blend_mode='multiply', layer_opacity=palette['canopy_opacity'],
                   global_light_layer=True, role='canopy_shade')
        rows.append(row)

    # Layer 3: Back-facing drainage & CAD contour slopes (Multiply).
    back_field = np.clip(-slope_sig, 0.0, 1.0) ** 0.92
    back_alpha = _upsample_alpha(back_field, size, lawn_mask)
    if back_alpha.getbbox() is not None and palette['back_opacity'] > 0:
        im = Image.new('RGBA', size, '#' + palette['back_hex'])
        im.putalpha(back_alpha)
        row = layer_record(im, frame, out / 'global-light-terrain-back.png', '全局光影 · 地形坡向背光')
        row.update(domain='lawn', blend_mode='multiply', layer_opacity=palette['back_opacity'],
                   global_light_layer=True, role='terrain_back_slope')
        rows.append(row)

    # Layer 4: Sunlit drainage & CAD contour slopes, masked out beneath tree canopies (Screen).
    sun_field = (np.clip(slope_sig, 0.0, 1.0) ** 0.92) * (1.0 - 0.85 * canopy_soft)
    sun_alpha = _upsample_alpha(sun_field, size, lawn_mask)
    if sun_alpha.getbbox() is not None and palette['sunlit_opacity'] > 0:
        im = Image.new('RGBA', size, '#' + palette['sunlit_hex'])
        im.putalpha(sun_alpha)
        row = layer_record(im, frame, out / 'global-light-terrain-sunlit.png', '全局光影 · 地形坡向迎光')
        row.update(domain='lawn', blend_mode='screen', layer_opacity=palette['sunlit_opacity'],
                   global_light_layer=True, role='terrain_sunlit_slope')
        rows.append(row)

    low_lawn = np.asarray(lawn_mask.resize(terrain['grid_size'], Image.Resampling.BILINEAR)) > 128
    canopy_mean = float(canopy_soft[low_lawn].mean()) if np.any(low_lawn) else 0.0
    summary = dict(
        global_light=global_light,
        drainage_slope_pct=terrain['drainage_slope_pct'],
        parcel_count=len(terrain['parcel_stats']),
        contoured_parcels=sum(1 for p in terrain['parcel_stats'] if p['contour_levels'] > 0),
        canopy_shade_mean=round(canopy_mean, 4),
        layers=[dict(name=r['name'], role=r['role'], blend_mode=r['blend_mode'],
                     layer_opacity=r['layer_opacity']) for r in rows],
        parcels=terrain['parcel_stats'],
    )
    return rows, summary


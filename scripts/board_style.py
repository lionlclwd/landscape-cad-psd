"""Map a presentation palette to the already registered CAD objects and their material plates."""
from functools import lru_cache
import json
from pathlib import Path
import re

from PIL import ImageColor
from shapely.geometry import Polygon
from shapely.ops import unary_union
from shapely.validation import make_valid

from activity_palettes import activity_legend_color, color_activity_faces
from landscape_elements import GROUND_ELEMENTS
from aesthetic_system import (
    audit_palette_contrast,
    ensure_accessible_accent_text,
    matches_forbidden,
    parse_forbidden_colors,
    relative_luminance,
    select_accessible_ink,
)


DEFAULT_LINEWORK = 'FFFFFF'
COURTS_AND_GREENWAYS_PATH = Path(__file__).resolve().parents[1] / 'references' / 'courts-and-greenways.json'
_DISABLE_TOKENS = {False, 'false', 'off', 'none', 'disabled'}
_AUTO_TOKENS = {None, '', True, 'auto', 'default', 'fixed'}
_TRACK_NAME_RE = re.compile(r'跑道|绿道|慢跑|漫步道|健身步道|慢行环路|慢行道|greenway|jogging|running\s*track', re.I)

STYLE_DEFAULT_TRACKS = {
    'watercolor-depth': ('gray_track', 'mid_gray_permeable'),
    'soft-canopy': ('gray_track', 'mid_gray_permeable'),
    'muted-green-ivory': ('gray_track', 'mid_gray_permeable'),
    'olive-courtyard': ('red_track', 'ochre_terracotta_red'),
    'woodland-pond': ('blue_track', 'deep_sea_blue'),
    'light-leaf-border': ('red_track', 'classic_iron_red'),
    'round-canopy-garden': ('blue_track', 'lake_blue_standard'),
    'fine-leaf-lawn': ('gray_track', 'mid_gray_permeable'),
    'warm-canopy-court': ('red_track', 'ochre_terracotta_red'),
    'blue-lake-ripples': ('blue_track', 'lake_blue_standard'),
    'round-canopy-minimal': ('gray_track', 'mid_gray_permeable'),
    'cloudwater-park': ('gray_track', 'mid_gray_permeable'),
    'luminous-nightscape': ('blue_track', 'deep_sea_blue'),
}


@lru_cache(maxsize=1)
def _courts_and_greenways_data():
    if not COURTS_AND_GREENWAYS_PATH.exists():
        return {'sports_courts': {}, 'greenways_and_jogging_tracks': {}}
    return json.loads(COURTS_AND_GREENWAYS_PATH.read_text('utf-8'))


def _scale_band(scale_value):
    try:
        s = float(scale_value or 1000)
    except (TypeError, ValueError):
        return '600-1000'
    if s <= 250:
        return '100-200'
    if s <= 600:
        return '300-600'
    if s <= 1000:
        return '600-1000'
    return '1000-2000'


def _match_catalog_key(catalog, query):
    """Match an entry by exact alias first, then by longest substring alias."""
    text = str(query or '').strip().lower()
    if not text:
        return None
    for key, entry in catalog.items():
        aliases = [key, entry.get('name_cn', ''), *(entry.get('aliases') or [])]
        if any(a and text == a.lower() for a in aliases):
            return key
    best_key = None
    best_len = 0
    for key, entry in catalog.items():
        aliases = [key, entry.get('name_cn', ''), *(entry.get('aliases') or [])]
        for alias in aliases:
            lowered = (alias or '').strip().lower()
            if lowered and lowered in text and len(lowered) > best_len:
                best_key = key
                best_len = len(lowered)
    return best_key


def resolve_court_palette(sport, preset=None, mode='plan_harmonized'):
    """Resolve a sport-specific fixed court palette from references/courts-and-greenways.json."""
    catalog = _courts_and_greenways_data().get('sports_courts') or {}
    sport_key = _match_catalog_key(catalog, sport)
    if not sport_key:
        raise ValueError(f'Unknown sports court type: {sport}')
    entry = catalog[sport_key]
    presets = entry['presets']
    preset_key = preset or entry['default_preset']
    if preset_key not in presets:
        raise ValueError(f'Unknown court preset {preset_key!r} for {sport_key}')
    spec = presets[preset_key]
    bucket = 'real_world_hex' if mode == 'real_world' else 'plan_harmonized_hex'
    swatches = spec[bucket]
    return {
        'sport': sport_key,
        'sport_cn': entry['name_cn'],
        'preset': preset_key,
        'preset_cn': spec['name_cn'],
        'mode': mode,
        'inner_court': swatches['inner_court'],
        'outer_apron': swatches['outer_apron'],
        'accent_zone': swatches['accent_zone'],
        'line_color': swatches['line_color'],
        'plan_graphic_width_m': entry['marking_spec']['plan_graphic_width_m'],
    }


def resolve_track_palette(track_style, mode='plan_harmonized', scale=1000):
    """Resolve blue/purple/red/gray/dual greenway track palette and explicit #FFFFFF white edging."""
    catalog = _courts_and_greenways_data().get('greenways_and_jogging_tracks') or {}
    variant = None
    white_edging_enabled = True
    if isinstance(track_style, dict):
        query = str(track_style.get('family') or track_style.get('color') or track_style.get('track') or '').strip().lower()
        variant = track_style.get('variant')
        mode = track_style.get('mode', mode)
        white_edging_enabled = bool(track_style.get('white_edging', True))
    else:
        query = str(track_style or '').strip().lower()
    family_key = _match_catalog_key(catalog, query)
    if not family_key:
        raise ValueError(f'Unknown greenway track color family: {track_style}')
    entry = catalog[family_key]
    variants = entry['variants']
    variant_key = variant or entry['default_variant']
    if variant_key not in variants:
        raise ValueError(f'Unknown track variant {variant_key!r} for {family_key}')
    spec = variants[variant_key]
    hex_field = 'real_world_hex' if mode == 'real_world' else 'plan_harmonized_hex'
    sec_field = 'secondary_real_world_hex' if mode == 'real_world' else 'secondary_plan_harmonized_hex'
    edging = dict(entry['white_edging'])
    band = _scale_band(scale)
    edging['required'] = white_edging_enabled
    edging['resolved_plan_width_m'] = edging['side_edge_plan_width_by_scale_m'][band]
    return {
        'family': family_key,
        'family_cn': entry['name_cn'],
        'variant': variant_key,
        'variant_cn': spec['name_cn'],
        'mode': mode,
        'surface_hex': spec[hex_field],
        'secondary_hex': spec.get(sec_field),
        'white_edging': edging,
    }


def default_track_style_for_style(style_id=None, *, scale=1000, forbidden_specs=()):
    """Pick a style-harmonized colored greenway track preset with #FFFFFF double white edging."""
    catalog = _courts_and_greenways_data().get('greenways_and_jogging_tracks') or {}
    if not catalog:
        return None
    candidates = []
    if style_id and style_id in STYLE_DEFAULT_TRACKS:
        candidates.append(STYLE_DEFAULT_TRACKS[style_id])
    if style_id:
        for family_key, entry in catalog.items():
            for variant_key, spec in (entry.get('variants') or {}).items():
                if style_id in (spec.get('recommended_styles') or []):
                    pair = (family_key, variant_key)
                    if pair not in candidates:
                        candidates.append(pair)
    for fallback_pair in (('blue_track', 'lake_blue_standard'), ('gray_track', 'mid_gray_permeable'), ('red_track', 'classic_iron_red')):
        if fallback_pair not in candidates and fallback_pair[0] in catalog:
            candidates.append(fallback_pair)
    for family_key, variant_key in candidates:
        info = resolve_track_palette({'family': family_key, 'variant': variant_key}, scale=scale)
        if not (forbidden_specs and matches_forbidden(info['surface_hex'], forbidden_specs)):
            info['auto_selected'] = True
            return info
    family_key, variant_key = candidates[0]
    info = resolve_track_palette({'family': family_key, 'variant': variant_key}, scale=scale)
    info['auto_selected'] = True
    return info


def default_court_palettes_for_style(style_id=None):
    """Pick style-harmonized fixed court palettes for every cataloged sport."""
    catalog = _courts_and_greenways_data().get('sports_courts') or {}
    resolved = {}
    for sport_key, entry in catalog.items():
        preset_key = None
        if style_id:
            for cand_key, spec in (entry.get('presets') or {}).items():
                if style_id in (spec.get('recommended_styles') or []):
                    preset_key = cand_key
                    break
        info = resolve_court_palette(sport_key, preset=preset_key)
        info['auto_selected'] = True
        resolved[sport_key] = info
    return resolved


def _sheet_px_per_m(cfg):
    if cfg.get('sheet_px_per_m'):
        return float(cfg['sheet_px_per_m'])
    if cfg.get('dpi') and cfg.get('scale'):
        return float(cfg['dpi']) / 25.4 * 1000.0 / float(cfg['scale'])
    return float(cfg.get('source_px_per_m') or 0)


def _loops_to_shape(loops):
    shape = None
    for ring in loops or []:
        if len(ring) < 3:
            continue
        poly = make_valid(Polygon(ring))
        if poly.is_empty:
            continue
        shape = poly if shape is None else shape.symmetric_difference(poly)
    return shape


def _extract_ribbon_loops(shape, px_per_m, edging):
    if shape is None or shape.is_empty or not edging or not edging.get('required', True) or px_per_m <= 0:
        return []
    inset_px = max(0.0, float(edging.get('side_edge_inset_m', 0.10)) * px_per_m)
    width_px = max(1.0, float(edging.get('resolved_plan_width_m', 0.24)) * px_per_m)
    # Only apply double-side white edging to track bodies wide enough to retain a visible colored core
    # between the two white side lines; narrow CAD zebra crossing bars remain crisp without white fill.
    core_margin = inset_px + width_px + max(1.0, 0.15 * px_per_m)
    core = shape.buffer(-core_margin, join_style=2)
    if core.is_empty:
        return []
    track_body = make_valid(core.buffer(core_margin + 0.5, join_style=2)).intersection(shape)
    if track_body.is_empty:
        return []
    outer = track_body.buffer(-inset_px, join_style=2) if inset_px > 0 else track_body
    inner = track_body.buffer(-(inset_px + width_px), join_style=2)
    ribbon = outer.difference(inner)
    if ribbon.is_empty:
        return []
    min_area = max(2.0, width_px)
    polys = [ribbon] if ribbon.geom_type == 'Polygon' else [g for g in getattr(ribbon, 'geoms', []) if g.geom_type == 'Polygon']
    out = []
    for p in polys:
        if p.area < min_area:
            continue
        ext = [list(pt) for pt in list(p.exterior.coords)[:-1]]
        if len(ext) < 3:
            continue
        out.append(ext)
        for h in p.interiors:
            hole = [list(pt) for pt in list(h.coords)[:-1]]
            if len(hole) >= 3:
                out.append(hole)
    return out


def build_track_edging_loops(loops, px_per_m, edging):
    """Build inner pure-white double-side edging rings along closed track ribbon polygons."""
    return _extract_ribbon_loops(_loops_to_shape(loops), px_per_m, edging)


def build_union_track_edging_loops(loop_groups, px_per_m, edging):
    """Union adjacent CAD track segments before generating continuous white double-side edging."""
    shapes = [s for loops in (loop_groups or []) for s in (_loops_to_shape(loops),) if s is not None and not s.is_empty]
    if not shapes:
        return []
    united = make_valid(unary_union(shapes))
    if len(shapes) > 1 and not united.is_empty:
        # Close hairline CAD hatch joints between adjacent track segments without distorting road width.
        united = make_valid(united.buffer(0.35, join_style=2).buffer(-0.35, join_style=2))
    return _extract_ribbon_loops(united, px_per_m, edging)


def linework_color(cfg):
    value = (cfg.get('presentation') or {}).get('linework_color', DEFAULT_LINEWORK)
    color = value.removeprefix('#').upper() if isinstance(value,str) else ''
    if len(color) != 6 or any(c not in '0123456789ABCDEF' for c in color):
        raise ValueError('Expected a six-digit presentation.linework_color')
    return color


def mix(first, second, weight):
    a, b = [ImageColor.getrgb('#' + s.lstrip('#')) for s in (first, second)]
    return ''.join(f'{round(x + (y - x) * weight):02X}' for x, y in zip(a, b))


def _safe_mix(base, other, weight, forbidden_specs):
    mixed = mix(base, other, weight)
    if forbidden_specs and matches_forbidden(mixed, forbidden_specs):
        return base
    return mixed


def _is_disabled(value):
    if isinstance(value, bool):
        return value is False
    return isinstance(value, str) and value.strip().lower() in ('false', 'off', 'none', 'disabled')


def _is_auto(value):
    if isinstance(value, bool):
        return value is True
    return value is None or (isinstance(value, str) and value.strip().lower() in ('', 'auto', 'default', 'fixed'))


def _resolve_courts_and_tracks(cfg, settings, *, style_id=None, forbidden_specs=(), force_track=False, force_courts=False):
    resolved_track = None
    resolved_edging = None
    surfaces = cfg.get('training', {}).get('surfaces', [])
    has_track_surface = force_track or any(r.get('palette_role') == 'track' for r in surfaces)
    raw_track_style = settings.get('track_style')
    if _is_disabled(raw_track_style):
        resolved_track = None
        resolved_edging = None
    elif raw_track_style and not _is_auto(raw_track_style):
        resolved_track = resolve_track_palette(raw_track_style, scale=cfg.get('scale', 1000))
        resolved_edging = resolved_track['white_edging']
    elif settings.get('track_edging'):
        base_edging = dict(_courts_and_greenways_data().get('white_edging_standard') or {})
        if isinstance(settings['track_edging'], dict):
            base_edging.update(settings['track_edging'])
        if base_edging:
            band = _scale_band(cfg.get('scale', 1000))
            base_edging['required'] = bool(base_edging.get('required', True))
            widths = base_edging.get('side_edge_plan_width_by_scale_m') or {}
            base_edging['resolved_plan_width_m'] = widths.get(band, 0.24)
            resolved_edging = base_edging
        if has_track_surface:
            resolved_track = default_track_style_for_style(style_id, scale=cfg.get('scale', 1000), forbidden_specs=forbidden_specs)
    elif has_track_surface or (raw_track_style is not None and _is_auto(raw_track_style)):
        resolved_track = default_track_style_for_style(style_id, scale=cfg.get('scale', 1000), forbidden_specs=forbidden_specs)
        if resolved_track:
            resolved_edging = resolved_track['white_edging']

    resolved_courts = {}
    raw_court_palettes = settings.get('court_palettes')
    has_courts = force_courts or bool(cfg.get('court_occurrences')) or any(r.get('palette_role') == 'court' for r in surfaces)
    if _is_disabled(raw_court_palettes):
        resolved_courts = {}
    elif raw_court_palettes in (True, 'default', 'fixed', 'auto'):
        resolved_courts = default_court_palettes_for_style(style_id if raw_court_palettes in (True, 'auto') else None)
    elif isinstance(raw_court_palettes, dict):
        for sport_key, preset_spec in raw_court_palettes.items():
            if isinstance(preset_spec, dict):
                info = resolve_court_palette(
                    sport_key,
                    preset=preset_spec.get('preset'),
                    mode=preset_spec.get('mode', 'plan_harmonized'),
                )
            else:
                info = resolve_court_palette(sport_key, preset=preset_spec)
            resolved_courts[info['sport']] = info
    elif has_courts:
        resolved_courts = default_court_palettes_for_style(style_id)

    legend_overrides = {}
    for occ in cfg.get('court_occurrences', []):
        preset_name = occ.get('palette_preset')
        info = None
        if preset_name:
            info = resolve_court_palette(occ.get('sport', ''), preset=preset_name)
            resolved_courts.setdefault(info['sport'], info)
        elif resolved_courts and occ.get('sport'):
            matched_key = _match_catalog_key(_courts_and_greenways_data().get('sports_courts') or {}, occ.get('sport', ''))
            if matched_key and matched_key in resolved_courts:
                info = resolved_courts[matched_key]
        if info:
            orig_surface = occ.setdefault('_orig_surface_color', occ.get('surface_color'))
            if orig_surface:
                legend_overrides[str(orig_surface).lstrip('#').upper()] = info['inner_court']
            occ['surface_color'] = info['inner_court']
            occ['outer_apron_color'] = info['outer_apron']
            occ['accent_zone_color'] = info['accent_zone']
            occ['line_color'] = info['line_color']
    return resolved_track, resolved_edging, resolved_courts, legend_overrides


def paint_settings(cfg, recipe):
    """A reference may supply individual swatches. Keep a role-specific fallback for each."""
    settings = cfg.get('presentation', {})
    palette = dict(settings.get('palette', {}))
    for key, entry in (recipe.get('target_palette') or {}).items():
        value = entry.get('active_hex') if isinstance(entry, dict) else entry
        if value:
            palette[key] = value.lstrip('#')
    style_id = None
    if isinstance(recipe, dict):
        style_id = recipe.get('base_profile_id') or recipe.get('style_id')
    if not style_id:
        style_id = settings.get('style_id')
    aesthetic = recipe.get('aesthetic_system') if isinstance(recipe, dict) else None
    hard_constraints = (aesthetic or {}).get('hard_constraints') or {}
    forbidden_raw = list(hard_constraints.get('forbidden_colors') or [])
    forbidden_specs = parse_forbidden_colors(forbidden_raw)
    resolved_track, resolved_edging, resolved_courts, legend_overrides = _resolve_courts_and_tracks(
        cfg, settings, style_id=style_id, forbidden_specs=forbidden_specs
    )
    if not palette:
        if not (resolved_track or resolved_edging or resolved_courts):
            return
        colors = {}
        if resolved_track:
            colors['track'] = resolved_track['surface_hex']
        cfg['paint'] = dict(
            palette_active=False,
            colors=colors,
            ink='293F38',
            muted='52665C',
            accent='A55D43',
            accent_text='A55D43',
            style_id=style_id,
            track_style=resolved_track,
            track_edging=resolved_edging,
            court_palettes=resolved_courts,
            legend_color_overrides=legend_overrides,
        )
        for rule in cfg.get('training', {}).get('surfaces', []):
            role = rule.get('palette_role')
            if role == 'track' and resolved_track:
                rule['tone'] = resolved_track['surface_hex']
            if role == 'court' and resolved_courts:
                rule['use_face_tone'] = True
        return
    medium = (recipe.get('axis_composition') or {}).get('texture_mode', settings.get('medium', 'photorealistic_textured'))
    p = lambda name, default: palette.get(name + '_hex', default)
    paper, lawn = p('paper_bg', cfg['solid']), p('site_base', cfg['sites'])
    plant, stone = p('planting', cfg['planting']), p('paving', 'BCC0B9')
    water, accent = p('water', '7B99A6'), p('accent', 'AD8773')
    dark = medium == 'nightscape_luminous' or relative_luminance(paper) < 0.22
    locked_roles = set((hard_constraints.get('brand_colors') or {}).keys())
    warm_locked = 'warm_paving' in locked_roles
    warm_base = p('warm_paving', stone) if warm_locked or 'paving' not in locked_roles else stone
    if forbidden_specs and 'paving' not in locked_roles and matches_forbidden(warm_base, forbidden_specs):
        warm_base = stone
    source_case = (recipe or {}).get('source_case') if isinstance(recipe, dict) else None
    if source_case:
        # Flat areas follow the original board's sampled colors. Textured
        # areas are drawn from that same board's material tiles.
        colors = dict(lawn=lawn, shade=plant, planting=plant, stone=stone,
                      sand=warm_base, parking=stone, court=stone, water=water,
                      track=stone, coping=stone, site=lawn)
    else:
        track = _safe_mix(stone, accent, .46 if not dark else .56, forbidden_specs)
        sand = warm_base if warm_locked or 'paving' in locked_roles else _safe_mix(warm_base, 'DBC3A0' if not dark else accent, .18, forbidden_specs)
        site = lawn if 'site_base' in locked_roles else _safe_mix(stone, lawn, .17, forbidden_specs)
        colors = dict(lawn=lawn, shade=_safe_mix(plant, lawn, .34, forbidden_specs), planting=plant, stone=stone,
                      sand=sand,
                      parking=_safe_mix(stone, '586459' if not dark else '0C141F', .29, forbidden_specs),
                      court=_safe_mix(plant, water, .45, forbidden_specs), water=water, track=track,
                      coping=_safe_mix(stone, paper if not dark else accent, .48, forbidden_specs), site=site)
    if dark:
        parking_ink = '121A24'
        colors['parking'] = _safe_mix(stone, parking_ink, .58, forbidden_specs)
        colors['parking_bay'] = _safe_mix(stone, parking_ink, .22, forbidden_specs)
    else:
        parking_ink = '626861'
        colors['parking'] = _safe_mix(stone, parking_ink, .60, forbidden_specs)
        colors['parking_bay'] = _safe_mix(stone, parking_ink, .33, forbidden_specs)

    if resolved_track:
        colors['track'] = resolved_track['surface_hex']

    cfg.update(solid=paper, sites=colors['site'], planting=plant)
    preferred_ink = ((aesthetic or {}).get('accessible_typography') or {}).get('ink', {}).get('hex') or ('E8EDE6' if dark else '293F38')
    preferred_muted = ((aesthetic or {}).get('accessible_typography') or {}).get('muted', {}).get('hex') or ('B7C8C2' if dark else '52665C')
    ink_choice = select_accessible_ink(paper, preferred_ink, min_ratio=4.5, kind='ink')
    muted_choice = select_accessible_ink(paper, preferred_muted, min_ratio=4.5, kind='muted')
    if dark or 'accent' in locked_roles:
        resolved_accent = accent
    else:
        tinted_accent = mix(accent, '895439', .30)
        resolved_accent = accent if (forbidden_specs and matches_forbidden(tinted_accent, forbidden_specs)) else tinted_accent
    accent_text_choice = ensure_accessible_accent_text(
        resolved_accent,
        paper,
        min_ratio=3.5,
        forbidden_specs=forbidden_specs,
    )
    base_palette = dict(paper_bg=paper, site_base=lawn, paving=stone, planting=plant, water=water, accent=resolved_accent)
    if warm_locked:
        base_palette["warm_paving"] = warm_base
    contrast_audit = audit_palette_contrast(
        base_palette,
        ink_hex=ink_choice['hex'],
        muted_hex=muted_choice['hex'],
        accent_text_hex=accent_text_choice['hex'],
        linework_hex=linework_color(cfg),
    )
    cfg['paint'] = dict(palette_active=True, medium=medium, colors=colors, paper=paper, dark=dark,
                        source_case=bool(source_case),
                        style_id=style_id,
                        brush_medium=(recipe.get('axis_composition') or {}).get('brush_medium', medium),
                        ink=ink_choice['hex'], muted=muted_choice['hex'],
                        accent=resolved_accent,
                        accent_text=accent_text_choice['hex'],
                        base_palette=base_palette,
                        locked_roles=sorted(locked_roles),
                        forbidden_colors=forbidden_raw,
                        contrast_audit=contrast_audit,
                        aesthetic_strategy=((aesthetic or {}).get('decision_axes') or {}).get('color_strategy'),
                        track_style=resolved_track,
                        track_edging=resolved_edging,
                        court_palettes=resolved_courts,
                        legend_color_overrides=legend_overrides)
    # Retain joints, stone coursing and the chosen construction material across media.
    texture_gain = {'flat_vector_clean':.00, 'minimalist_matte_paper':.24, 'collage_graphic':.38,
                    'watercolor_soft_wash':.44, 'celadon_ink_wash':.42, 'nightscape_luminous':.50,
                    'modular_stone_textured':1.08}.get(medium, .86)
    for rule in cfg['training']['surfaces']:
        role = rule.get('palette_role')
        if role in colors:
            rule.update(tone=colors[role], contrast=round(rule.get('contrast',1)*texture_gain,3))
        if role == 'parking' and rule['groups'] == ['parking']:
            rule['use_face_tone'] = True
        if role == 'court' and resolved_courts:
            rule['use_face_tone'] = True


def surface_selection(rule, obj):
    handle, _, label = obj['name'].partition(' ')
    return (('ids' not in rule or handle in rule['ids']) and
            ('patterns' not in rule or label in rule['patterns']) and
            ('name_match' not in rule or rule['name_match'] in obj['name']))


def lawn_faces(fields, rules, excluded_ids=()):
    """Use the same last applicable material assignment as the vector base."""
    field_rules = [rule for rule in reversed(rules) if 'fields' in rule['groups']]
    lawns, other = [], []
    for face in fields:
        rule = next((rule for rule in field_rules if surface_selection(rule, face)), {})
        is_lawn = rule.get('palette_role') in ('lawn', 'shade') and face['name'].split()[0] not in excluded_ids
        (lawns if is_lawn else other).append(face)
    return lawns, other


def color_geometry(cfg, geom, detail_specs):
    overrides = cfg.get('object_colors', {})
    for group in ('site', 'paving', 'planting', 'landscape', 'extra'):
        for face in geom.get(group, []):
            handle = face['name'].partition(' ')[0]
            if handle in overrides:
                color = str(overrides[handle]).removeprefix('#').upper()
                if not re.fullmatch('[0-9A-F]{6}', color):
                    raise ValueError('Invalid object color: ' + handle)
                face.update(color=color, locked_color=color)

    def is_track(face):
        return _TRACK_NAME_RE.search(face.get('name', '') + ' ' + face.get('source_layer', ''))

    ink = linework_color(cfg)
    for item in geom.get('court_lines', []):
        item['color'] = ink
    for key, (_, width) in cfg.get('line_styles', {}).items():
        cfg['line_styles'][key] = ['#' + ink, width]
    for name, specs in detail_specs.items():
        detail_specs[name] = [('#' + ink, width, lines) for _, width, lines in specs]
    scale = cfg.get('presentation', {})
    paint = cfg.get('paint')
    forbidden_specs = parse_forbidden_colors((paint or {}).get('forbidden_colors') or [])
    sports_catalog = _courts_and_greenways_data().get('sports_courts') or {}
    court_frames = {occ['frame'] for occ in cfg.get('court_occurrences', []) if occ.get('frame')}
    activity_report = color_activity_faces(
        geom, style_id=(paint or {}).get('style_id') or scale.get('style_id') or cfg.get('training', {}).get('profile'),
        setting=scale.get('activity_palettes'), forbidden_specs=forbidden_specs, palette=(paint or {}).get('colors'),
        is_court=lambda face, name: is_track(face) or face['name'].partition(' ')[0] in court_frames
        or _match_catalog_key(sports_catalog, name) is not None,
    )
    if activity_report:
        if not paint:
            paint = cfg['paint'] = dict(palette_active=False, colors={}, ink='293F38', muted='52665C')
        paint['activity_palettes'] = activity_report
        for entry in cfg.get('legend', []):
            if color := activity_legend_color(entry['label'], activity_report):
                entry['color'] = color
    has_named_track = any(
        is_track(item)
        for grp in ('paving', 'fields', 'extra')
        for item in geom.get(grp, [])
    )
    has_geom_courts = bool(geom.get('court_base'))
    if not paint and (has_named_track or has_geom_courts):
        settings = cfg.get('presentation', {})
        resolved_track, resolved_edging, resolved_courts, legend_overrides = _resolve_courts_and_tracks(
            cfg, settings, style_id=settings.get('style_id'),
            force_track=has_named_track, force_courts=has_geom_courts,
        )
        if resolved_track or resolved_edging or resolved_courts:
            colors = {'track': resolved_track['surface_hex']} if resolved_track else {}
            paint = dict(
                palette_active=False, colors=colors, ink='293F38', muted='52665C',
                accent='A55D43', accent_text='A55D43', style_id=settings.get('style_id'),
                track_style=resolved_track, track_edging=resolved_edging,
                court_palettes=resolved_courts, legend_color_overrides=legend_overrides,
            )
            cfg['paint'] = paint
    if not paint:
        return
    palette_active = paint.get('palette_active', True)
    colors = paint.get('colors') or {}
    source_case = bool(paint.get('source_case'))
    locked_roles = set(paint.get('locked_roles') or [])
    # Late-bind track/court palettes when geometry auto-recognized courts or named tracks after paint_settings().
    if (has_named_track and not paint.get('track_style') and not _is_disabled(scale.get('track_style'))) or (
        has_geom_courts and not paint.get('court_palettes') and not _is_disabled(scale.get('court_palettes'))
    ):
        late_track, late_edging, late_courts, late_legend = _resolve_courts_and_tracks(
            cfg, scale, style_id=paint.get('style_id') or scale.get('style_id'),
            forbidden_specs=forbidden_specs, force_track=has_named_track, force_courts=has_geom_courts,
        )
        if late_track and not paint.get('track_style'):
            paint['track_style'] = late_track
            paint['track_edging'] = late_edging
            colors['track'] = late_track['surface_hex']
            for rule in cfg.get('training', {}).get('surfaces', []):
                if rule.get('palette_role') == 'track':
                    rule['tone'] = late_track['surface_hex']
        if late_courts and not paint.get('court_palettes'):
            paint['court_palettes'] = late_courts
            for rule in cfg.get('training', {}).get('surfaces', []):
                if rule.get('palette_role') == 'court':
                    rule['use_face_tone'] = True
        if late_legend:
            paint.setdefault('legend_color_overrides', {}).update(late_legend)
    focus = scale.get('focus', {})
    main_beds=set(focus.get('primary_beds',[]))
    edge_beds=set(focus.get('backdrop_beds',[]))
    main_paving=set(focus.get('paving_ids',[]))
    court_palettes = paint.get('court_palettes') or {}
    track_edging = paint.get('track_edging')
    court_frame_sports = {}
    if court_palettes:
        for occ in cfg.get('court_occurrences', []):
            matched_key = _match_catalog_key(sports_catalog, occ.get('sport', ''))
            if occ.get('frame') and matched_key and matched_key in court_palettes:
                court_frame_sports[occ['frame']] = matched_key
    rules = cfg.get('training', {}).get('surfaces', [])
    fallback = dict(planting='planting', site='site', fields='lawn', parking='parking', paving='stone',
                    landscape='stone', hardscape_paving='stone', planter_rims='coping', water_context='water',
                    extra='stone', court_base='court', underlay='site')
    legend_map = dict(paint.get('legend_color_overrides') or {})
    track_loop_groups = []
    for group, items in geom.items():
        if group in GROUND_ELEMENTS:
            for item in items:
                if item.get('palette_role') == 'stone' and 'stone' in colors:
                    item['color'] = colors['stone']
            continue
        if group not in fallback:
            continue
        for item in items:
            role = fallback[group]
            matched_rule = None
            for rule in rules:
                if 'palette_role' in rule and group in rule['groups'] and surface_selection(rule,item):
                    role = rule['palette_role']
                    matched_rule = rule
            if role != 'track' and group in ('paving', 'fields', 'extra') and is_track(item):
                role = 'track'
            old = item['color']
            if (group == 'fields' and matched_rule and matched_rule.get('original_turf_tile')
                    and float(matched_rule.get('opacity', 1.0)) < 0.999 and 'lawn' in colors):
                color = colors['lawn']
            else:
                color = colors[role] if (palette_active or role in colors) else old
            key = item['name'].split()[0]
            court_apron_applied = False
            if group == 'court_base' and court_palettes:
                sport_label = item.get('sport') or item.get('name', '')
                matched_key = _match_catalog_key(sports_catalog, sport_label)
                if matched_key and matched_key in court_palettes:
                    zone = item.get('court_zone') or 'inner_court'
                    color = court_palettes[matched_key].get(zone, court_palettes[matched_key]['inner_court'])
            elif group == 'extra' and court_palettes:
                matched_key = court_frame_sports.get(key)
                if not matched_key and any(tag in item['name'] for tag in ('活动区', '球场', '缓冲', '外围')):
                    matched_key = _match_catalog_key(sports_catalog, item['name'])
                if matched_key and matched_key in court_palettes:
                    color = court_palettes[matched_key]['outer_apron']
                    court_apron_applied = True
            if (cfg.get('visual_hierarchy') or {}).get('active') and group=='fields' and role in ('lawn','shade'):
                color=colors['lawn']
            elif palette_active and not source_case and group=='fields' and key in main_beds:
                highlight = scale.get('palette',{}).get('sunlit_lawn_hex') if not scale.get('named_style') else None
                if role in ('lawn','shade') and 'site_base' not in locked_roles:
                    candidate = highlight or mix(color,'C8CD8C' if not paint['dark'] else '718369',.32)
                    if not (forbidden_specs and matches_forbidden(candidate, forbidden_specs)):
                        color = candidate
            elif palette_active and not source_case and group=='fields' and key in edge_beds:
                if role in ('lawn','shade') and 'site_base' not in locked_roles:
                    color=_safe_mix(color,colors['planting'],.42,forbidden_specs)
            elif palette_active and not source_case and group=='paving' and key in main_paving:
                if 'paving' not in locked_roles:
                    color=_safe_mix(color,'E1DCCB' if not paint['dark'] else paint['accent'],.34,forbidden_specs)
            elif palette_active and not source_case and group=='fields' and role in ('lawn','shade') and 'site_base' not in locked_roles:
                color=_safe_mix(color,colors['stone'],.16,forbidden_specs)
            if palette_active and not source_case and not court_apron_applied and group == 'extra' and '活动区' in item['name']:
                color = _safe_mix(colors['court'], colors['stone'], .35, forbidden_specs)
            if palette_active and group == 'parking' and '车位' in item['name']:
                color = colors['parking_bay']
            if role == 'track' and paint.get('track_style'):
                item.pop('locked_color', None)
                color = colors['track']
            elif 'locked_color' in item:
                color = item['locked_color']
            elif matched_rule and 'finish_base' in matched_rule and role == matched_rule['palette_role']:
                color = matched_rule['finish_base']
                item['finish_target'] = matched_rule['finish_target']
            item['color'] = color
            legend_map[old] = item.get('finish_target', color)
            if role == 'track' and track_edging and track_edging.get('required', True) and item.get('loops'):
                track_loop_groups.append(item['loops'])
    if track_loop_groups and track_edging and track_edging.get('required', True):
        px_per_m = _sheet_px_per_m(cfg)
        edge_rings = build_union_track_edging_loops(track_loop_groups, px_per_m, track_edging)
        if edge_rings:
            geom['track_edging'] = [{
                'name': '绿道跑道 · 白色收边',
                'color': track_edging.get('side_edge_color', 'FFFFFF'),
                'loops': edge_rings,
            }]
    for entry in cfg.get('legend', []):
        if entry.get('color') in legend_map and not activity_legend_color(entry['label'], activity_report):
            entry['color'] = legend_map[entry['color']]

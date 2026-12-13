"""Registered, independently editable surface finishes for the landscape CASE library."""
import numpy as np
from PIL import Image, ImageFilter, ImageStat

from aesthetic_system import matches_forbidden, parse_forbidden_colors
from board_style import mix
from site_light import mask_for
from style_asset_cases import BUNDLE, RULES, load
from surface_profiles import FINISHES, finish_info
from trained_plan_assets import layer_record


def balance_plate(target, mean, opacity, source_alpha):
    desired = tuple(bytes.fromhex(target))
    source = tuple(bytes.fromhex(mean))
    for goal, value in zip(desired, source):
        if goal == value:
            continue
        room = min(26, 255-goal if value < goal else goal)
        opacity = min(opacity, room/(abs(goal-value)+room)/max(source_alpha, .001))
    level = min(254, int(opacity*255))
    amount = level/255*source_alpha
    fill = bytes(max(0, min(255, round((goal-amount*value)/(1-amount)))) for goal,value in zip(desired, source))
    return level, fill.hex().upper()


def configure_finish(cfg, library):
    selection = cfg['training'].get('asset_selection') or {}
    profile = selection.get('profile')
    paint = cfg.get('paint') or {}
    independent = selection.get('id')=='psd/1174578184'
    if (profile not in FINISHES or not paint.get('palette_active') or
            (not independent and (selection.get('format') or selection.get('case') not in ('one','two','three','native')))):
        return None
    settings = FINISHES[profile]
    ppm = cfg['dpi']/25.4*1000/cfg['scale']
    origin = cfg.get('source_origin_px', (0, 0))
    anchor = [round(offset + point*ppm/cfg.get('source_px_per_m', ppm))
              for offset, point in zip(cfg.get('map_offset', (0, 0)), origin, strict=True)]
    preset = next(row['render_preset'] for row in load(RULES.with_name('style-profiles.json'))['profiles']
                  if row['id'] == profile)
    locked = set(paint.get('locked_roles') or [])
    forbidden = parse_forbidden_colors(paint.get('forbidden_colors'))
    colors = paint['colors']
    overrides = paint.get('surface_palette_overrides') or {}
    targets = {}
    inks = {}
    for domain, role in [('lawn', 'site_base'), ('water', 'water')]:
        base = colors[domain]
        setting = overrides.get('fields_primary' if domain == 'lawn' else 'water') or {}
        tone = (setting.get('tone') or preset[role+'_hex']).lstrip('#')
        if role in locked or matches_forbidden(tone, forbidden):
            tone = base
        targets[domain] = tone
        bright = ('F0F3D7' if domain == 'lawn' else 'F1FAFA') if not paint['dark'] else (
            '8BAC7F' if domain == 'lawn' else '7DD2EC')
        deep = '0B171F' if paint['dark'] else ('203F26' if domain == 'lawn' else '173344')
        inks[domain] = [mix(tone, deep, .74), mix(tone, bright, .80)]
        inks[domain] = [color if not matches_forbidden(color, forbidden) else paint['ink'] for color in inks[domain]]
    plant = (overrides.get('fields_shade') or {}).get('tone') or preset['planting_hex']
    for variant, weight in [('shade', .28), ('deep_shade', .53)]:
        tone = mix(targets['lawn'], plant, weight)
        targets[variant] = targets['lawn'] if 'site_base' in locked or matches_forbidden(tone, forbidden) else tone
    if independent and not locked and not forbidden:
        targets['shade']=plant
    finish = dict(finish_info(profile), case_id=selection['id'], anchor_px=anchor, inks=inks, targets=targets,
                  opacity_range=preset['surface_opacity_range'], saturation_band=preset['saturation_target_band'],
                  canopy=settings['canopy'], wash=settings['wash'], material_plates=[])
    if independent and 'water' not in locked and not forbidden:
        finish['pool_layers']={key:load(RULES.with_name(selection['catalog']))['materials'][key]
                               for key in ('PARK-DEEP','PARK-MAX','PARK-GLINT')}
    samples = {}
    for rule in cfg['training']['surfaces']:
        role = rule.get('palette_role')
        if role not in ('lawn', 'shade', 'water'):
            continue
        variant = 'deep_shade' if rule.get('original_turf_tile') == 'deep_shade' else role
        tone = targets[variant]
        rule.update(finish_target=tone, finish_base=tone)
        if rule.get('case_flat_fill'):
            continue
        key = rule['asset']
        if key not in samples:
            with Image.open(library['materials'][key]['path']) as source:
                sample = source.convert('RGB')
                sample.thumbnail((512, 512))
                stats = ImageStat.Stat(sample)
                samples[key] = (max(stats.stddev), bytes(map(round, stats.mean)).hex().upper(),source.width)
        deviation, mean, width = samples[key]
        if not rule.get('native_material_role'):
            rule['display_repeat_m']=min(rule['display_repeat_m'],width*cfg['dpi']/300/ppm)
        if independent:
            paper_mm=16 if role=='water' else 9
            rule['display_repeat_m']=min(rule['display_repeat_m'],paper_mm*cfg['scale']/1000)
        if rule.get('native_material_role'):
            deviation *= rule.get('contrast', 1)
            rule['tone'] = tone
            mean = tone
        target = settings['water_rms' if role == 'water' else 'turf_rms']
        strategy = 'water' if role == 'water' else ('fields_primary' if variant == 'lawn' else 'fields_shade')
        setting = overrides.get(strategy) or {}
        upper = min(finish['opacity_range'][1], setting.get('opacity', finish['opacity_range'][1]))
        amount = min(upper, target*setting.get('contrast', 1)/max(.01, deviation)) if deviation else upper
        opacity, fill = balance_plate(tone, mean, amount, round(rule['opacity']*255)/255)
        palette_role = 'water' if role == 'water' else 'site_base'
        if palette_role in locked or matches_forbidden(mean, forbidden) or matches_forbidden(fill, forbidden):
            opacity, fill = 0, tone
        rule.update(finish_base=fill, finish_opacity=opacity, texture_anchor_px=anchor)
        finish['material_plates'].append(dict(name=rule['name'], role=role, asset=key,
                                              source_deviation=round(deviation, 3), layer_opacity=opacity,
                                              target=tone, fill=fill, source_mean=mean))
    cfg['surface_finish'] = finish
    return finish


def _noise(box, spacing, seed):
    left, top, right, bottom = box
    step_x, step_y = [max(1, round(value)) for value in spacing]
    start_x, start_y = left//step_x-2, top//step_y-2
    end_x, end_y = (right-1)//step_x+3, (bottom-1)//step_y+3
    horizontal = np.arange(start_x, end_x, dtype=np.int64).astype(np.uint32)[None, :]
    vertical = np.arange(start_y, end_y, dtype=np.int64).astype(np.uint32)[:, None]
    hashed = horizontal*73856093 ^ vertical*19349663 ^ np.uint32(seed*83492791 & 0xffffffff)
    hashed = (hashed ^ (hashed >> 16))*np.uint32(0x7feb352d)
    hashed = (hashed ^ (hashed >> 15))*np.uint32(0x846ca68b)
    values = (hashed >> 8).astype(np.float32)/8388608 - 1
    if step_x == step_y == 1:
        return values[2:-2, 2:-2]
    crop = (left-start_x*step_x, top-start_y*step_y, right-start_x*step_x, bottom-start_y*step_y)
    extent = ((end_x-start_x)*step_x, (end_y-start_y)*step_y)
    return np.asarray(Image.fromarray(values).resize(extent, Image.Resampling.BICUBIC).crop(crop))


def relief(profile, domain, box, ppm, dpi, edge):
    grain = dpi/300
    if np.isscalar(edge):
        edge=np.full((box[3]-box[1],box[2]-box[0]),edge,dtype=np.float32)
    unit = grain * min(23, max(12, 16*(ppm/(15.748*grain))**.22))

    def pattern(width, height, seed):
        return _noise(box, (width*unit, height*unit), seed)

    if domain=='water' and not FINISHES[profile]['water_rms']:
        return -.60*edge**5
    if profile=='muted-green-ivory' and domain=='lawn':
        return -.11*edge**3
    cloud = pattern(3.8, 3.2, 7)
    if domain == 'lawn':
        paper = _noise(box, (grain, grain), 19)
        if profile == 'luminous-nightscape':
            return .039*pattern(.16,.24,17) + .04*cloud + .014*paper + .056*edge
        if profile=='cloudwater-park':
            return .067*cloud + .047*pattern(.24,.31,17) + .026*paper - .19*edge
        if profile=='fine-leaf-lawn':
            return .048*pattern(.26,4,81) + .012*paper - .084*edge
        if profile=='round-canopy-garden':
            return .035*cloud + .065*pattern(.21,.26,17) + .044*paper - .10*edge
        return .021*cloud + .014*paper - .096*edge
    if domain == 'water':
        if profile!='luminous-nightscape':
            return .024*cloud - .36*edge**3
        ripple = pattern(1.15, .105, 62)
        streak = pattern(3.4, .38, 88)
        glint = np.maximum(0, ripple+.38*streak+.26*cloud-.63)
        return .037*cloud + .028*streak + .22*glint + (.069+.058*ripple)*edge
    raise ValueError(f'Unknown landscape finish: {profile}/{domain}')


def finish_pixels(finish, domain, mask, frame, ppm, dpi):
    bounds = mask.getbbox()
    if not bounds:
        return None
    profile = finish['style_id']
    radius = max(1.5, min(2.1*ppm, dpi*.14))
    soft = mask.filter(ImageFilter.GaussianBlur(radius))
    result = Image.new('RGBA', (bounds[2]-bounds[0], bounds[3]-bounds[1]))
    dark, light = [np.frombuffer(bytes.fromhex(color), dtype=np.uint8) for color in finish['inks'][domain]]
    origin_x, origin_y = finish['anchor_px']
    pool = {}
    if domain=='water':
        for key,record in finish.get('pool_layers',{}).items():
            with Image.open(BUNDLE/'modern-park'/record['file']) as source:
                pool[key]=np.asarray(source.convert('RGBA'))
    for top in range(bounds[1], bounds[3], 512):
        for left in range(bounds[0], bounds[2], 512):
            clip = left, top, min(left+512, bounds[2]), min(top+512, bounds[3])
            area = mask.crop(clip)
            if not area.getbbox():
                continue
            edge = np.clip((255-np.asarray(soft.crop(clip), dtype=np.float32))/127, 0, 1)
            box = (left+frame[0]-origin_x, top+frame[1]-origin_y, clip[2]+frame[0]-origin_x, clip[3]+frame[1]-origin_y)
            value = relief(profile, domain, box, ppm, dpi, edge)
            pixels = np.empty((*value.shape, 4), dtype=np.uint8)
            pixels[..., :3] = np.where(value[..., None] > 0, light, dark)
            pixels[..., 3] = np.rint(np.minimum(.62, np.abs(value))*np.asarray(area))
            if pool:
                def sample(key):
                    art=pool[key]
                    indices=[]
                    for start,stop,extent in zip(box[:2],box[2:],art.shape[1::-1]):
                        phase=np.floor(np.arange(start,stop)*22/ppm).astype(int)%(2*extent)
                        indices.append(np.minimum(phase,2*extent-1-phase))
                    return art[indices[1][:,None],indices[0][None,:]]
                depth=np.clip(edge*1.4,0,1)
                shade=np.where((edge>.74)[...,None],sample('PARK-MAX'),sample('PARK-DEEP'))
                sparkle=sample('PARK-GLINT')
                shade[...,3]=np.rint(depth*np.asarray(area))
                flecks=np.clip(_noise(box,(6*ppm,4*ppm),93)*1.7+.21,0,1)
                sparkle[...,3]=np.rint(sparkle[...,3]*(1-depth)*flecks*np.asarray(area)/255)
                pixels=np.asarray(Image.alpha_composite(Image.fromarray(shade),Image.fromarray(sparkle)))
            result.paste(Image.fromarray(pixels), (left-bounds[0], top-bounds[1]))
    if not result.getbbox():
        return None
    position = (frame[0]+bounds[0], frame[1]+bounds[1])
    return result, position


def build_finishes(cfg, domains, out):
    frame = cfg['map_frame']
    ppm = cfg['dpi']/25.4*1000/cfg['scale']
    rows = []
    for domain in ('lawn', 'water'):
        if domains[domain][0]:
            mask = mask_for(*domains[domain], frame)
            finish = cfg['surface_finish']
            rendered = finish_pixels(finish, domain, mask, frame, ppm, cfg['dpi'])
            if rendered:
                name = ('草坪质感 · ' if domain == 'lawn' else '水面质感 · ')+finish[domain]
                row = layer_record(*rendered, out/f'finish-{domain}.png', name)
                rows.append(dict(row, domain=domain, style_id=finish['style_id'], case_id=finish['case_id']))
    return rows

"""Style-bound, paper-sized vector north symbols for landscape boards."""
import math


PRESETS = {
    'watercolor-depth': '水彩笔锋',
    'soft-canopy': '矩尺折角',
    'muted-green-ivory': '纤线开环',
    'olive-courtyard': '月洞庭印',
    'woodland-pond': '山脊等高',
    'light-leaf-border': '花叶叠纸',
    'round-canopy-garden': '圆章路标',
    'fine-leaf-lawn': '细叶分度',
    'warm-canopy-court': '林叶双瓣',
    'blue-lake-ripples': '潮汐航标',
    'round-canopy-minimal': '庭院双环',
    'luminous-nightscape': '星芒夜航',
    'cloudwater-park': '白枝水环',
}


def preset_info(profile):
    if profile not in PRESETS:
        raise ValueError(f'No matching north symbol for landscape style: {profile}')
    return dict(style_id=profile, name=PRESETS[profile], size_mm=16)


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('North direction and size must be finite numbers')
    return value


def direction(spec, matrix):
    if not isinstance(spec, dict) or not isinstance(spec.get('source'), str) or not spec['source'].strip():
        raise ValueError('An explicit north direction requires a reviewed source')
    if set(spec) - {'source', 'clockwise_deg', 'cad_vector', 'size_mm'}:
        raise ValueError('North symbol follows the selected style; check north_arrow fields')
    if 'size_mm' in spec and not 12 <= _number(spec['size_mm']) <= 16.5:
        raise ValueError('A3 north symbol size must be 12–16.5 mm')
    if ('clockwise_deg' in spec) == ('cad_vector' in spec):
        raise ValueError('Supply either clockwise_deg from sheet up or a CAD north vector')
    if 'clockwise_deg' in spec:
        return _number(spec['clockwise_deg']) % 360
    vector = spec['cad_vector']
    if not isinstance(vector, (list, tuple)) or len(vector) != 2:
        raise ValueError('Expected a two-component CAD north vector')
    east, up = map(_number, vector)
    if not isinstance(matrix, (list, tuple)) or len(matrix) != 2 or any(
            not isinstance(row, (tuple, list)) or len(row) < 2 for row in matrix):
        raise ValueError('CAD north needs a two-row CAD to sheet transform')
    horizontal, vertical = [_number(east*_number(row[0]) + up*_number(row[1])) for row in matrix]
    if not horizontal and not vertical:
        raise ValueError('Zero length north vector on the sheet')
    return math.degrees(math.atan2(horizontal, -vertical)) % 360


def symbol_colors(paper, paint):
    from aesthetic_system import contrast_ratio, matches_forbidden, parse_forbidden_colors, select_accessible_ink
    from board_style import mix
    forbidden = parse_forbidden_colors(paint.get('forbidden_colors'))
    ink = select_accessible_ink(paper, paint.get('ink') or '293F38')['hex']
    if forbidden and matches_forbidden(ink, forbidden):
        ink = next((color for color in (paint.get('muted'), '000000', 'FFFFFF') if color
                    and not matches_forbidden(color, forbidden) and contrast_ratio(color, paper) >= 4.5), None)
    if not ink or contrast_ratio(ink, paper) < 4.5:
        raise ValueError('No permitted legible north symbol ink on this paper')

    locked = set(paint.get('locked_roles') or [])

    def visible(color, minimum=3, role=None):
        if not color or (forbidden and matches_forbidden(color, forbidden)):
            return ink
        if role in locked:
            return color if contrast_ratio(color, paper) >= minimum else ink
        for weight in (0, .2, .4, .6, .8):
            candidate = mix(color, ink, weight)
            if contrast_ratio(candidate, paper) >= minimum and not (forbidden and matches_forbidden(candidate, forbidden)):
                return candidate
        return ink

    colors = paint.get('colors') or {}
    accent = paint.get('accent') if 'accent' in locked else paint.get('accent_text') or paint.get('accent')
    water = ((paint.get('surface_palette_overrides') or {}).get('water') or {}).get('tone') or colors.get('water')
    if 'water' in locked or (water and matches_forbidden(water, forbidden)):
        water = colors.get('water')
    return dict(paper=paper, ink=ink, muted=visible(paint.get('muted') or '52665C'),
                accent=visible(accent or 'A55D43', role='accent'),
                leaf=visible(colors.get('planting'), role='planting'), water=visible(water, role='water'),
                soft=visible(mix(paper, ink, .30), 1.45))


def _turn(point, degrees):
    radians = math.radians(degrees)
    cosine, sine = math.cos(radians), math.sin(radians)
    return point[0]*cosine-point[1]*sine, point[0]*sine+point[1]*cosine


def _arc(radius, start=0, stop=360, center=(0, 0)):
    steps = max(4, math.ceil(abs(stop-start)/4))
    points = [_turn((0, -radius), start+(stop-start)*index/steps) for index in range(steps+1)]
    if stop-start == 360:
        points.pop()
    return [(center[0]+point[0], center[1]+point[1]) for point in points]


def _band(radius, thickness, start, stop, center=(0, 0)):
    return _arc(radius, start, stop, center) + _arc(radius-thickness, start, stop, center)[::-1]


def _curve(first, second, third, last):
    points = []
    for index in range(25):
        ratio = index/24
        rest = 1-ratio
        weights = (rest**3, 3*ratio*rest**2, 3*ratio**2*rest, ratio**3)
        points.append(tuple(sum(value*weight for value, weight in zip(axis, weights)) for axis in zip(first, second, third, last)))
    return points


def _motif(profile):
    parts = []

    def add(name, color, *loops):
        parts.append((name, color, loops))

    def ticks(degrees, start, stop, half):
        return [[_turn(point, angle) for point in [(-half, -stop), (half, -stop), (half, -start), (-half, -start)]] for angle in degrees]

    if profile == 'muted-green-ivory':
        add('开环', 'muted', _band(63, 2.6, 21, 339))
        add('水平刻度', 'ink', *ticks([90, 270], 51, 76, 1.6))
        add('针尖', 'ink', [(0, -78), (12, 23), (0, 8), (-12, 23)])
        add('尾点', 'accent', _arc(5, center=(0, 39)))
    elif profile == 'round-canopy-minimal':
        add('外环', 'muted', _arc(73), _arc(70))
        add('内环', 'soft', *[_band(61, 2.6, bearing+6, bearing+84) for bearing in range(0, 360, 90)])
        add('分度', 'muted', *ticks([90, 180, 270], 52, 67, 1.5))
        add('针尖', 'ink', [(0, -65), (0, 42), (-19, 9)])
        add('灰绿针翼', 'leaf', [(0, -65), (19, 9), (0, 42)])
        add('轴心', 'paper', _arc(6, center=(0, 9)))
    elif profile == 'warm-canopy-court':
        add('林缘', 'muted', _band(67, 2.8, 34, 165), _band(67, 2.8, 195, 326))
        add('针尖', 'ink', _curve((0, -78), (-8, -48), (-71, 8), (-4, 46)) + [(-8, 9)])
        add('叶翼', 'leaf', _curve((4, -65), (16, -28), (66, -1), (3, 39)))
        add('叶脉', 'ink', [(-2, 6), (2, 5), (2, 59), (-2, 59)])
        add('种点', 'accent', _arc(5.5, center=(0, 69)))
    elif profile == 'soft-canopy':
        corner = [(-63, -63), (-32, -63), (-32, -58), (-58, -58), (-58, -32), (-63, -32)]
        add('矩尺', 'muted', *[[_turn(point, angle) for point in corner] for angle in range(0, 360, 90)])
        add('轴线', 'muted', *ticks([90, 270], 40, 68, 1.6))
        add('针尖', 'ink', [(0, -71), (33, 29), (0, 10), (-33, 29)])
        add('竖标', 'accent', [(-4, 25), (4, 25), (4, 64), (-4, 64)])
    elif profile == 'blue-lake-ripples':
        add('港湾', 'muted', _band(70, 3, 26, 108), _band(70, 3, 252, 334))
        add('针尖', 'ink', [(0, -74), (-3, 13), (-38, 22)])
        add('帆影', 'water', [(4, -56), (35, 16), (4, 12)])
        for index, width in enumerate((63, 44)):
            level = 35 + 17*index
            wave = _curve((-width, level), (-width*.25, level-18), (width*.25, level+18), (width, level))
            add('水纹 '+str(index+1), 'water', wave + [(point[0], point[1]+4.5) for point in wave[::-1]])
    elif profile == 'woodland-pond':
        add('等高弧', 'muted', *[_band(radius, 2.6, 125, 235, (0, -7)) for radius in (54, 67, 80)])
        add('针尖', 'ink', [(0, -75), (51, 24), (0, -15), (-51, 24)])
        add('次峰', 'accent', [(0, -5), (28, 18), (0, 10), (-28, 18)])
        add('基点', 'ink', _arc(4.5, center=(0, 29)))
    elif profile == 'olive-courtyard':
        add('月洞', 'ink', _arc(73), _arc(70))
        add('回纹', 'muted', *[_band(64, 2.4, bearing+8, bearing+82) for bearing in range(0, 360, 90)])
        add('东西刻线', 'muted', *ticks([90, 270], 42, 66, 1.5))
        add('针尖', 'ink', [(0, -65), (11, -7), (36, 1), (10, 6), (0, 31), (-10, 6), (-36, 1), (-11, -7)])
        add('朱印', 'accent', [(-9, 40), (9, 40), (9, 58), (-9, 58)])
        add('印心', 'paper', [(-4, 44), (-1, 44), (-1, 51), (4, 51), (4, 54), (-4, 54)])
    elif profile == 'watercolor-depth':
        add('淡洗', 'soft', _arc(56, center=(-7, 5)))
        for index, (start, end) in enumerate(((38, 206), (217, 314))):
            outer = _arc(70, start, end)
            inner = _arc(66, start, end)
            arc = [(point[0]+1.3*math.sin(step*.46), point[1]+1.1*math.sin(step*.61)) for step, point in enumerate(outer)]
            add('手绘边 '+str(index+1), 'muted', arc+inner[::-1])
        add('针尖', 'ink', [(0, -78), (-4, 12), (-30, 36), (-25, 19), (-17, -5)])
        add('笔锋', 'leaf', [(3, -62), (13, -19), (29, 32), (1, 11)])
        add('点彩', 'accent', _arc(6, center=(56, -47)), _arc(3, center=(67, -56)))
    elif profile == 'light-leaf-border':
        add('衬纸', 'soft', [(-67, -21), (35, -49), (62, 42), (-35, 64)])
        add('色纸', 'accent', [(11, -64), (61, 46), (9, 27), (-30, 60)])
        add('针尖', 'ink', [(0, -78), (28, 24), (-3, 9), (-51, 45)])
        add('折面', 'paper', [(0, -59), (-3, 4), (-28, 22)])
    elif profile == 'round-canopy-garden':
        add('圆章', 'ink', _arc(71))
        add('针尖', 'paper', [(0, -53), (36, 31), (0, 14), (-36, 31)])
        add('定位点', 'accent', _arc(8, center=(0, 39)))
    elif profile == 'fine-leaf-lawn':
        add('半环', 'muted', _band(70, 2.4, 31, 145), _band(70, 2.4, 215, 329))
        add('刻度', 'muted', *ticks(range(45,360,45), 57, 67, 1.4))
        add('针尖', 'ink', [(0,-79),(0,48),(-16,12)])
        add('红叶', 'accent', [(3,-54),(18,12),(3,44)])
    elif profile == 'cloudwater-park':
        add('池岸', 'water', _band(74, 4, 24, 336))
        add('绿岛', 'leaf', _arc(56, center=(0,4)))
        add('针尖', 'ink', [(0,-78),(17,2),(0,-9),(-17,2)])
        add('白枝', 'paper', [(-2,-23),(2,-23),(2,51),(-2,51)],
            *[[(side*2,level),(side*span,level-24),(side*span,level-20),(side*2,level+5)]
              for level,span in ((12,28),(29,44),(45,30)) for side in (-1,1)])
    elif profile == 'luminous-nightscape':
        add('星轨', 'muted', _band(63, 2.4, 18, 342))
        add('星位', 'accent', *[_arc(3.2, center=_turn((0, -74), bearing)) for bearing in range(30, 360, 30)])
        add('星芒', 'ink', [(0, -22), (11, -6), (54, 0), (10, 7), (0, 49), (-10, 7), (-54, 0), (-11, -6)])
        add('针尖', 'accent', [(0, -81), (13, 0), (0, 13), (-13, 0)])
        add('轴孔', 'paper', _arc(5))
    else:
        raise ValueError('Missing north symbol geometry for '+profile)
    return parts


def build_symbol(profile, colors, center, diameter, clockwise_deg, *, backing=False):
    info = preset_info(profile)
    scale = _number(diameter)/240
    if scale <= 0:
        raise ValueError('North symbol diameter must be positive')
    angle = _number(clockwise_deg) % 360
    layers = []

    def project(point):
        return [round(origin + scale*value, 5) for origin, value in zip(center, point, strict=True)]

    def draw(name, role, rings):
        layers.append(dict(name=name, color=colors[role], loops=[[project(point) for point in ring] for ring in rings]))

    if backing:
        draw('同色纸底', 'paper', [_arc(120)])
    for name, role, rings in _motif(profile):
        if name == '定位点':
            from aesthetic_system import contrast_ratio
            if contrast_ratio(colors[role], colors['ink']) < 3:
                role = 'paper'
        draw(name, role, [[_turn(point, angle) for point in ring] for ring in rings])
    label_center = _turn((0, -99), angle)
    letter = [(-10, 13), (-10, -13), (-5, -13), (6, 5), (6, -13), (10, -13), (10, 13),
              (5, 13), (-6, -5), (-6, 13)]
    draw('北向 N', 'ink', [[(label_center[0]+point[0], label_center[1]+point[1]) for point in letter]])
    return dict(name='指北针 · '+info['name'], children=layers)


def board_symbol(cfg, matrix):
    paint = cfg.get('paint') or {}
    training = cfg.get('training') or {}
    profile = (training.get('asset_selection') or {}).get('profile') or training.get('profile') or paint.get('style_id')
    spec = cfg.get('north_arrow')
    if spec is None or spec is False:
        info = preset_info(profile) if profile in PRESETS else dict(style_id=profile)
        return None, dict(info, status='cad_axes')
    angle = direction(spec, matrix)
    info = preset_info(profile)
    size = spec.get('size_mm', info['size_mm'])
    header = min(1, cfg.get('map_frame', [132, 465])[1]/465)
    center = [4050, round(218*header)]
    diameter = size*cfg['dpi']/25.4
    if center[1]-diameter/2 < 24 or center[1]+diameter/2 > round(405*header)-24:
        raise ValueError('Insufficient clear space for a north symbol in the A3 header')
    colors = symbol_colors(cfg['solid'], paint)
    group = build_symbol(profile, colors, center, diameter, angle, backing=True)
    info.update(status='drawn', group=group['name'], size_mm=size, center=center, clockwise_deg=angle,
                source=spec['source'], direction_spec=spec, colors=colors)
    return group, info


def check_symbol(psd, group, center, angle):
    from psd_tools.constants import Tag
    saved, = [layer for layer in psd if layer.name == group['name']]
    if not saved.is_visible() or saved.opacity != 255 or len(saved) != len(group['children']):
        raise ValueError('Missing or hidden north symbol shapes')
    error = 0
    bearings = {}
    for layer, item in zip(saved, group['children'], strict=True):
        if (layer.name != item['name'] or layer.kind != 'shape' or not layer.is_visible()
                or not layer.vector_mask or layer.opacity != 255):
            raise ValueError('Changed north symbol layer: '+item['name'])
        fill = layer.tagged_blocks.get_data(Tag.SOLID_COLOR_SHEET_SETTING)[b'Clr ']
        actual = bytes(round(float(fill[key])) for key in (b'Rd  ', b'Grn ', b'Bl  '))
        if actual != bytes.fromhex(item['color']):
            raise ValueError('Changed north symbol color: '+layer.name)
        for path, expected in zip(layer.vector_mask.paths, item['loops'], strict=True):
            points = [(point.anchor[1]*psd.width, point.anchor[0]*psd.height) for point in path]
            error = max(error, max(math.dist(first, last) for first, last in zip(points, expected, strict=True)))
            if layer.name in ('针尖', '北向 N'):
                target = points[0] if layer.name == '针尖' else [(min(axis)+max(axis))/2 for axis in zip(*points)]
                bearings[layer.name] = math.degrees(math.atan2(target[0]-center[0], center[1]-target[1])) % 360
    if error > .01 or len(bearings) != 2 or any(abs(math.remainder(value-angle, 360)) > .01 for value in bearings.values()):
        raise ValueError('Incorrect north direction or vector geometry')
    return dict(group=group['name'], shapes=len(saved), max_error_px=error, clockwise_deg=angle, measured_deg=bearings)


def audit_board_symbol(psd, job, registration, boxes):
    info = job['north_arrow']
    if info != registration['north_arrow']:
        raise ValueError('North symbol registration differs from the print job')
    groups = [layer for layer in psd if layer.name.startswith('指北针 · ')]
    if info['status'] == 'cad_axes':
        if groups or not {'X', 'Y', 'CAD'} <= set(boxes):
            raise ValueError('Unverified north direction must retain the CAD axes')
        return info
    recipe = registration.get('applied_style_recipe') or {}
    owner = (recipe.get('axis_composition') or {}).get('render_medium') or recipe.get('style_id')
    if info['status'] != 'drawn' or len(groups) != 1 or (owner and info['style_id'] != owner):
        raise ValueError('North symbol must follow the active rendering style')
    angle = direction(info['direction_spec'], registration['cad_to_sheet'])
    if (abs(math.remainder(angle-info['clockwise_deg'], 360)) > .0001
            or info['size_mm'] != info['direction_spec'].get('size_mm', 16)
            or info['source'] != info['direction_spec']['source']):
        raise ValueError('North symbol disagrees with its orientation source')
    diameter = info['size_mm']*job['dpi']/25.4
    center = info['center']
    group = build_symbol(info['style_id'], info['colors'], center, diameter, angle, backing=True)
    result = check_symbol(psd, group, center, angle)
    left, top, right, bottom = groups[0].bbox
    header_rule, = [item for layer in job['layers'] for item in layer['children'] if item['name'] == '页眉界线']
    header_bottom = min(point[1] for point in header_rule['loops'][0])
    if not 0 <= left < right <= psd.width or not 0 <= top < bottom <= header_bottom:
        raise ValueError('Clipped north symbol or symbol outside header')
    for label, bounds in boxes.items():
        if min(right, bounds[2]) > max(left, bounds[0]) and min(bottom, bounds[3]) > max(top, bounds[1]):
            raise ValueError('North symbol overlaps '+label)
    return dict(result, status='drawn', style_id=info['style_id'], source=info['source'], size_mm=info['size_mm'])

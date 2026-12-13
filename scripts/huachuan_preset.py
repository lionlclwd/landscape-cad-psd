import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import re

import ezdxf
from ezdxf import bbox, path
from ezdxf.addons import Importer
from ezdxf.enums import TextEntityAlignment
from ezdxf.math import Matrix44


ASSETS = Path(__file__).resolve().parents[1] / 'assets' / 'huachuan-09'
PRESET = ASSETS / 'preset.json'
LIBRARY = ASSETS / 'symbols-and-fills.dxf'
DWG_SHA = '9fa487bb9a2c8bdccf9b3d73de3c8b62ed13458ca5f82e41bbe70a4e4dcd251a'
PRESET_ID = 'huayong'
DEFAULT_PLANTING_PRESET = PRESET_ID
PRESET_NAME = '华甬预设'
PRESET_DISPLAY_NAME = '华甬预设（划船社区09地块纯线稿施工图预设）'
PRESET_ALIASES = ('华甬预设', '华甬', 'huayong', '预设01', 'preset_01', 'ningbo', '宁波')
NO_SOLID_COLOR_FILL = True
ROWS = {
    'T': ('乔木','A997C', '''A99C3/A99C2 A99C9/A99CE A99A9/A99B0 A99AE/A99B1 A99BD/A99C8 A9AC7/A9AC6
        A9B54/A9F10 A9A65/A9A5F A99B2/A99B7 A99B9/A9973 A99D7/A99D6 A99D1/A99CF'''),
    'M': ('中层小乔与大灌木','A990C', '''A9947/A9965 A9A57/A9B0C A9B65/A9B66 A9B5E/A9B5D A9B62/A9F11 F9051/F9057
        A9925/A9944 A9953/A9952 A9BA0/A9B9A A9967/A9966 A9ADC/A9ADD A9B9F/A9B9E'''),
    'B': ('修剪球','A990C', '''A9A03/A9A18 A9A02/FEDE6 A9A2D/A9A2C A9A06/A99FC A9A26/A9A22 A9A48/A9A50
        A9A4B/A9A4F A9A0D/A99FE A9A0A/A99FD A9A35/FEDE7 A9AA3/A9A84'''),
    'S': ('灌木片植与绿篱','A981F', '1120F6 A98DC A9AB6 1120EB A9866 1120D7 A9875 A985E 112103'),
    'G': ('地被及宿根','A981F', 'A989D A9AB5 A98E5 A98AC 1120E2 135F3E 135F47 135F50 A988B'),
    'F': ('混合花境','A981F', '112129'),
    'L': ('草坪','A981F', 'A982C 11214F'),
}
ROLE_BY_LAYER = {
    '01-草坪': '草坪与屋面草坪', '00海绵 下凹式绿地': '海绵绿地', 'YYYLH': '花箱绿化',
    '01-花境': '混合花境', '01-地被': '地被与灌木边界',
    'YYY铺装': '铺装排版', 'YYY铺装填充': '铺装面纹理', 'YYY铺装装饰': '铺装装饰',
    'YYY沥青': '车行面纹理', '0二次过街': '过街与交通', 'ZT-非机动车位': '非机动车位',
    'ZT车棚': '车棚构件', '-l-drain': '排水构件', 'P_S集水井': '集水井', '00海绵 透水管': '透水管',
    '0-调蓄池': '调蓄池', '集水井': '集水井', '煤气管道': '燃气管道', '-l-light': '照明符号',
    'DIM_ELEV': '竖向标注', 'DIM_SYMB': '图纸标注', 'DIM_IDEN':'图纸标注',
    'S_其它': '其他场地符号', 'G-图框':'图框', 'TK':'图框',
}
LANDSCAPE_ROLES = {
    '草坪与屋面草坪', '海绵绿地', '混合花境',
    '铺装排版', '铺装面纹理', '铺装装饰', '车行面纹理', '过街与交通', '非机动车位',
}
PLANT_LAYER_BY_GROUP = {
    'T': ('01-上层乔木', 3),
    'M': ('01-中层乔木', 3),
    'B': ('01-灌木球', 3),
}
LAYER_LAWN = '01-草坪'
LAYER_FLOWER = '01-花境'
LAYER_GROUNDCOVER = '01-地被'
LAYER_SPONGE = '00海绵 下凹式绿地'
LAYER_ANNOTATION = '01-种植标注'
ANNOTATION_COLOR_ACI = 1
GROUNDCOVER_COLOR_ACI = 200
GROUNDCOVER_ZIGZAG_EFFECTIVE_SCALE = 5.0
ZIGZAG_LINETYPE_PATTERN = (
    'A,.00254,-5.08,[131,ltypeshp.shx,x=-5.08,s=5.08],'
    '-10.16,[131,ltypeshp.shx,r=180,x=5.08,s=5.08],-5.08'
)
ZIGZAG_LINETYPE_LENGTH = 20.32254
ZIGZAG_LINETYPE_DESCRIPTION = r'Zig zag /\/\/\/\/\/\/\/\/\/\/\/\/\/\/\/\/\/\/\/\/\/\/\/'
FLOWER_HATCH_ID = 'H_FLOWER'
FLOWER_PATTERN_NAME = '花圃'
FLOWER_DEFAULT_SCALE = 480.0
FLOWER_COLOR_ACI = 200
FLOWER_DIAG_HALF = 0.21 / math.sqrt(2.0)
FLOWER_DIAG_GAP = -(math.sqrt(2.0) - 0.42)
FILL_ALIASES = {
    'lawn': 'H036',
    'l01': 'H036',
    '草坪': 'H036',
    '地面草坪': 'H036',
    'roof_lawn': 'H036.02',
    'l02': 'H036.02',
    '屋面草坪': 'H036.02',
    'sunken_green': 'H038',
    'sponge': 'H038',
    '海绵绿地': 'H038',
    '下凹绿地': 'H038',
    '下凹式绿地': 'H038',
    'flower': FLOWER_HATCH_ID,
    'flower_border': FLOWER_HATCH_ID,
    'f01': FLOWER_HATCH_ID,
    '花境': FLOWER_HATCH_ID,
    '混合花境': FLOWER_HATCH_ID,
}
XDATA = 'HC09_PRESET'
LEGEND_SIZES = (4200, 3000)
SYMBOL_TEXT_STYLE = 'HY-SYMBOL'
ANNOTATION_STYLE = 'HY-ANNO'
ANNOTATION_WIDTH_FACTOR = 0.75
ANNOTATIONS = {
    'plant': {'layer': LAYER_ANNOTATION, 'color': ANNOTATION_COLOR_ACI, 'height_mm_on_paper': 2.5, 'text': '名称'},
    'paving': {'layer': LAYER_ANNOTATION, 'color': ANNOTATION_COLOR_ACI, 'height_mm_on_paper': 2.5, 'text': '图案名'},
    'ground': {'layer': LAYER_ANNOTATION, 'color': ANNOTATION_COLOR_ACI, 'height_mm_on_paper': 2.5, 'text': '类别 面积m²'},
    'lawn': {'layer': LAYER_ANNOTATION, 'color': ANNOTATION_COLOR_ACI, 'height_mm_on_paper': 2.5, 'text': '草坪 面积m²'},
    'flower': {'layer': LAYER_ANNOTATION, 'color': ANNOTATION_COLOR_ACI, 'height_mm_on_paper': 2.5, 'text': '花境 面积m²'},
    'groundcover': {'layer': LAYER_ANNOTATION, 'color': ANNOTATION_COLOR_ACI, 'height_mm_on_paper': 2.5, 'text': '名称 面积m²'},
    'legend': {'layer': LAYER_ANNOTATION, 'color': ANNOTATION_COLOR_ACI, 'height_mm_on_paper': 3.5, 'text': '图例与标题'},
    'reference': {'layer': LAYER_ANNOTATION, 'color': ANNOTATION_COLOR_ACI, 'height_mm_on_paper': 2.5, 'text': '类别 图案名'},
}


def resolve_preset_alias(name=None):
    token = '' if name is None else str(name).strip()
    if not token:
        return DEFAULT_PLANTING_PRESET
    low = token.casefold()
    for alias in PRESET_ALIASES:
        if low == alias.casefold():
            return PRESET_ID
    raise ValueError(f'Unknown preset alias: {name!r}')


def load_planting_preset(name=None):
    selected = resolve_preset_alias(name)
    index = json.loads(PRESET.read_text(encoding='utf-8'))
    if index.get('preset_id') != selected or not index.get('no_solid_color_fill'):
        raise ValueError('绿化施工图预设与华甬纯线稿规则不一致')
    return index


def verify_linework(doc):
    for block in doc.blocks:
        for entity in block:
            if entity.dxf.hasattr('true_color') or entity.dxftype() == 'SOLID' or (
                entity.dxftype() == 'HATCH' and (entity.dxf.solid_fill or entity.gradient is not None)
            ):
                raise ValueError(f'华甬施工图不允许实心填充、渐变或 RGB：{block.name}/{entity.dxf.handle}')


def prepare_planting_layout(layout):
    if not layout.is_any_paperspace:
        raise ValueError('请传入新建的施工图纸空间布局')
    layout.dxf_layout.dxf.layout_flags &= ~1
    layout.doc.header['$PSLTSCALE'] = 0
    for viewport in layout.query('VIEWPORT'):
        if viewport.dxf.id == 1:
            viewport.dxf.layer = '0'


def resolve_fill_id(fill_id):
    token = str(fill_id or '').strip()
    if not token:
        raise ValueError('Empty fill id')
    return FILL_ALIASES.get(token.casefold(), token)


def ensure_layer(doc, name, color, lineweight=None):
    if name not in doc.layers:
        attribs = {'color': color}
        if lineweight is not None:
            attribs['lineweight'] = lineweight
        elif name == LAYER_ANNOTATION:
            attribs['lineweight'] = 13
        doc.layers.new(name, dxfattribs=attribs)
    return name


def ensure_text_style(doc, name=ANNOTATION_STYLE, width=ANNOTATION_WIDTH_FACTOR):
    if name not in doc.styles:
        doc.styles.new(name, dxfattribs={'font': 'SIMPLEX', 'bigfont': 'GBCBIG', 'width': width})
    return name


def ensure_zigzag_linetype(doc):
    if doc.styles.find_shx('ltypeshp.shx') is None:
        doc.styles.add_shx('ltypeshp.shx')
    if 'ZIGZAG' not in doc.linetypes:
        doc.linetypes.add(
            'ZIGZAG',
            pattern=ZIGZAG_LINETYPE_PATTERN,
            length=ZIGZAG_LINETYPE_LENGTH,
            description=ZIGZAG_LINETYPE_DESCRIPTION,
        )
    return 'ZIGZAG'


def flower_border_pattern(scale=FLOWER_DEFAULT_SCALE, color=FLOWER_COLOR_ACI):
    s = float(scale)
    d = FLOWER_DIAG_HALF * s
    diag_dash = 0.42 * s
    diag_gap = FLOWER_DIAG_GAP * s
    lines = [
        [0.0, [-0.25 * s, 0.0], [s, s], [0.50 * s, -1.50 * s]],
        [90.0, [0.0, -0.25 * s], [-s, s], [0.50 * s, -1.50 * s]],
        [45.0, [-d, -d], [-s, s], [diag_dash, diag_gap]],
        [135.0, [d, -d], [s, s], [diag_dash, diag_gap]],
    ]
    return dict(
        name=FLOWER_PATTERN_NAME,
        solid=False,
        color=color,
        rgb=None,
        pattern_type=0,
        double=0,
        lines=lines,
        world_angle=0.0,
        world_scale=float(scale),
    )


def _visual_text_width(text, height, width_factor=ANNOTATION_WIDTH_FACTOR):
    units = 0.0
    for ch in str(text):
        units += 1.0 if ord(ch) > 127 and ch not in ('²', '³', '·', '—') else 0.62
    return max(units, 1.0) * height * width_factor


def format_annotation_text(kind, name, area_m2=None, code=None):
    if kind == 'lawn':
        label_name = name or '草坪'
        return f'{label_name} {area_m2:.1f}m²' if area_m2 is not None else label_name
    if kind == 'flower':
        label_name = name or '花境'
        return f'{label_name} {area_m2:.1f}m²' if area_m2 is not None else label_name
    if kind in ('ground', 'groundcover'):
        return f'{name} {area_m2:.1f}m²' if area_m2 is not None else str(name)
    if kind == 'paving':
        return f'{name}' if not code else f'{code} {name}'
    return str(name)


def annotation_text(layout, kind, text, xy, height, align='LEFT'):
    doc = layout.doc
    style = ensure_text_style(doc, ANNOTATION_STYLE, width=ANNOTATION_WIDTH_FACTOR)
    spec = ANNOTATIONS.get(kind, ANNOTATIONS['reference'])
    layer = ensure_layer(doc, spec['layer'], spec['color'])
    entity = layout.add_text(
        text,
        height=height,
        dxfattribs={
            'layer': layer,
            'style': style,
            'color': 256,
            'width': ANNOTATION_WIDTH_FACTOR,
        },
    )
    alignment = getattr(TextEntityAlignment, align, TextEntityAlignment.LEFT) if isinstance(align, str) else align
    return entity.set_placement(xy, align=alignment)


def draw_unified_leader(layout, text, anchor, at_mm=None, plot_scale=300.0, text_height=None, direction=None):
    doc = layout.doc
    style = ensure_text_style(doc, ANNOTATION_STYLE, width=ANNOTATION_WIDTH_FACTOR)
    layer = ensure_layer(doc, LAYER_ANNOTATION, ANNOTATION_COLOR_ACI)
    height = float(text_height) if text_height is not None else ANNOTATIONS['ground']['height_mm_on_paper'] * float(plot_scale)
    ax, ay = float(anchor[0]), float(anchor[1])
    if at_mm is None:
        dir_sign = -1.0 if direction == 'left' else 1.0
        ex, ey = ax + dir_sign * height * 2.2, ay + height * 1.8
    else:
        if len(at_mm) != 2 or not all(map(math.isfinite, at_mm)):
            raise ValueError('Invalid annotation insertion point')
        ex, ey = float(at_mm[0]), float(at_mm[1])
        if direction == 'left':
            dir_sign = -1.0
        elif direction == 'right':
            dir_sign = 1.0
        else:
            dir_sign = -1.0 if ex < ax else 1.0
    shelf_len = max(height * 2.4, _visual_text_width(text, height, ANNOTATION_WIDTH_FACTOR) + height * 0.65)
    sx = ex + dir_sign * shelf_len
    sy = ey
    dot = layout.add_circle((ax, ay), radius=height * 0.20, dxfattribs={'layer': layer, 'color': 256})
    leader = layout.add_lwpolyline([(ax, ay), (ex, ey), (sx, sy)], dxfattribs={'layer': layer, 'color': 256})
    text_x = min(ex, sx) + height * 0.30
    text_y = ey + height * 0.25
    text_entity = layout.add_text(
        text,
        height=height,
        dxfattribs={
            'layer': layer,
            'style': style,
            'color': 256,
            'width': ANNOTATION_WIDTH_FACTOR,
        },
    ).set_placement((text_x, text_y), align=TextEntityAlignment.LEFT)
    return text_entity, leader, dot


def label(layout, kind, text, anchor, options, scale):
    if options is False:
        return None
    if options is None or options is True:
        options = {}
    spec = ANNOTATIONS.get(kind, ANNOTATIONS['reference'])
    height = float(options.get('height_mm', spec['height_mm_on_paper'] * float(scale)))
    at_mm = options.get('at_mm')
    if at_mm is not None and (len(at_mm) != 2 or not all(map(math.isfinite, at_mm))):
        raise ValueError('Invalid annotation insertion point')
    if options.get('leader', True):
        return draw_unified_leader(
            layout,
            text,
            anchor,
            at_mm=at_mm,
            plot_scale=scale,
            text_height=height,
            direction=options.get('direction'),
        )
    xy = at_mm if at_mm is not None else anchor
    return annotation_text(layout, kind, text, xy, height)


def digest(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def tag(entity, *values):
    entity.set_xdata(XDATA, [(1000, value) for value in values])


def _resolve_entity_color(source, entity, ref):
    color = int(entity.dxf.color)
    if 1 <= color <= 255:
        return color
    if color == 256:
        layer = source.layers.get(entity.dxf.layer) if entity.dxf.layer in source.layers else None
        if layer is not None:
            layer_color = abs(int(layer.dxf.color))
            if 1 <= layer_color <= 255:
                return layer_color
        return 7
    ref_color = int(ref.dxf.color)
    if 1 <= ref_color <= 255:
        return ref_color
    if ref_color == 256 and ref.dxf.layer in source.layers:
        layer_color = abs(int(source.layers.get(ref.dxf.layer).dxf.color))
        if 1 <= layer_color <= 255:
            return layer_color
    return 7


def block_crown_diameter_mm(block):
    geom = [entity for entity in block if entity.dxftype() not in ('TEXT', 'MTEXT')]
    if not geom:
        raise ValueError(f'Block {block.name} has no vector geometry')
    ext = bbox.extents(geom)
    return float(max(ext.size.x, ext.size.y))


def _sanitize_block_name(name):
    cleaned = re.sub(r'[<>\\/"=:;?,*|`\s]+', '_', str(name)).strip('_')
    return cleaned or 'CUSTOM'


def build_custom_species_block(doc, template_block_name, species_label, block_name=None):
    if template_block_name not in doc.blocks:
        raise KeyError(f'Template block not found: {template_block_name}')
    label_text = str(species_label).strip()
    if not label_text:
        raise ValueError('species_label must be non-empty')
    target_name = block_name or f'{template_block_name}-{_sanitize_block_name(label_text)}'
    if target_name in doc.blocks:
        return target_name
    template = doc.blocks[template_block_name]
    style = ensure_text_style(doc, SYMBOL_TEXT_STYLE, width=1.0)
    new_block = doc.blocks.new(target_name)
    text_color = 7
    base_height = None
    base_width = 1.0
    geom_entities = []
    for entity in template:
        if entity.dxftype() in ('TEXT', 'MTEXT'):
            if 1 <= int(entity.dxf.color) <= 255:
                text_color = int(entity.dxf.color)
            if entity.dxftype() == 'TEXT':
                base_height = float(entity.dxf.height)
                base_width = float(getattr(entity.dxf, 'width', 1.0) or 1.0)
            continue
        copied = entity.copy()
        copied.dxf.discard('true_color')
        new_block.add_entity(copied)
        geom_entities.append(copied)
    ext = bbox.extents(geom_entities)
    crown_diam = float(max(ext.size.x, ext.size.y))
    center_x, center_y = float(ext.center.x), float(ext.center.y)
    height = base_height if base_height is not None else crown_diam * 0.25
    max_text_width = crown_diam * 0.68
    est_width = _visual_text_width(label_text, height, base_width)
    width_factor = base_width
    if est_width > max_text_width and est_width > 0:
        ratio = max_text_width / est_width
        if ratio >= 0.72:
            width_factor = max(0.65, base_width * ratio)
        else:
            width_factor = 0.75
            height = height * (max_text_width / _visual_text_width(label_text, height, width_factor))
    new_block.add_text(
        label_text,
        height=height,
        dxfattribs={
            'layer': '0',
            'style': style,
            'color': text_color,
            'width': width_factor,
        },
    ).set_placement((center_x, center_y), align=TextEntityAlignment.MIDDLE_CENTER)
    return target_name


def draw_groundcover_boundary(
    layout,
    points,
    layer=LAYER_GROUNDCOVER,
    color=GROUNDCOVER_COLOR_ACI,
    effective_scale=GROUNDCOVER_ZIGZAG_EFFECTIVE_SCALE,
    closed=True,
    xdata=None,
):
    doc = layout.doc
    ensure_layer(doc, layer, color)
    ensure_zigzag_linetype(doc)
    doc_ltscale = float(doc.header.get('$LTSCALE', 1.0) or 1.0)
    entity_ltscale = float(effective_scale) / doc_ltscale if doc_ltscale > 0 else float(effective_scale)
    pts = list(points)
    fmt = 'xyb' if pts and len(pts[0]) >= 3 else 'xy'
    poly = layout.add_lwpolyline(
        pts,
        format=fmt,
        close=closed,
        dxfattribs={
            'layer': layer,
            'color': color,
            'linetype': 'ZIGZAG',
            'ltscale': entity_ltscale,
        },
    )
    if xdata:
        tag(poly, *[str(item) for item in xdata])
    return poly


def add_plant(source, target, row, handle):
    ref = source.entitydb[handle]
    circles = list(ref.block().query('CIRCLE'))
    loc = min(circles, key=lambda item: item.dxf.radius)
    matrix = ref.matrix44()
    center = matrix.transform(loc.ocs().to_wcs(loc.dxf.center))
    block = target.blocks.new('HC09-' + row['id'])
    symbol_style = ensure_text_style(target, SYMBOL_TEXT_STYLE, width=1.0)
    label = []
    geom_colors = set()
    text_colors = set()
    for entity in ref.virtual_entities():
        if entity.dxftype() == 'INSERT':
            raise ValueError(f'Unexpected nested legend {handle}')
        resolved_color = _resolve_entity_color(source, entity, ref)
        entity.transform(Matrix44.translate(-center.x, -center.y, -center.z))
        entity.dxf.layer = '0'
        entity.dxf.color = resolved_color
        entity.dxf.discard('true_color')
        if entity.dxftype() in ('TEXT', 'MTEXT'):
            txt = entity.plain_text().strip()
            label.append(txt)
            text_colors.add(resolved_color)
            entity.dxf.style = symbol_style
        else:
            geom_colors.add(resolved_color)
            lt = str(entity.dxf.get('linetype', 'BYLAYER'))
            if lt not in ('BYLAYER', 'BYBLOCK', 'Continuous') and lt not in target.linetypes:
                entity.dxf.discard('linetype')
        entity.xdata = None
        block.add_entity(entity)
    row['block'] = block.name
    row['legend'] = handle
    row['original_block_name'] = ref.dxf.name
    row['original_block_label'] = ' / '.join(label)
    row['embedded_species_label'] = ' / '.join(label)
    row['symbol_aci'] = sorted(geom_colors)[0] if geom_colors else 3
    row['text_aci'] = sorted(text_colors)[0] if text_colors else row['symbol_aci']
    row['crown_diameter_mm'] = round(block_crown_diameter_mm(block), 2)
    row['default_layer'] = PLANT_LAYER_BY_GROUP[row['id'][0]][0]
    row['original_insertion_scale'] = [ref.dxf.xscale, ref.dxf.yscale, ref.dxf.zscale]
    row['insert_center_mm'] = [center.x, center.y]


def plant_rows(source, target):
    text = list(source.modelspace().query('TEXT MTEXT'))
    result = []
    for group, (category, table, identifiers) in ROWS.items():
        for n, identifier in enumerate(identifiers.split(), 1):
            name, _, legend = identifier.partition('/')
            main = source.entitydb[name]
            line = []
            for cell in text:
                position = cell.dxf.insert
                if main.dxf.insert.x-7300 < position.x < main.dxf.insert.x+(90000 if legend else 140000) and abs(position.y-main.dxf.insert.y)<950:
                    line.append((position.x,cell.dxf.handle,cell.plain_text()))
            line.sort()
            row = dict(id=f'{group}{n:02}', category=category, name=main.plain_text(), table=table,
                       table_name_cell=name, unit='株' if legend else '按原表单位',
                       cells=[dict(handle=handle,text=value) for _,handle,value in line],
                       height_cm=next((value for _,_,value in line if '苗高' in value),None),
                       girth_cm=next((value for _,_,value in line if any(w in value for w in ('胸径','地径'))),None),
                       crown_cm=next((value for _,_,value in line if '冠幅' in value),None))
            if legend:
                add_plant(source,target,row,legend)
                row['source_table_quantity'] = next((int(value) for xx,_,value in line if 757000<xx<769000 and value.isdigit()),None)
            result.append(row)
    return result


def category_for(scope, layer, pattern):
    if layer in ROLE_BY_LAYER:
        return ROLE_BY_LAYER[layer]
    if scope == 'paper':
        return '图框与图例'
    if 'WALL' in layer.upper() or '墙' in layer:
        return '建筑墙体'
    if 'COLU' in layer.upper() or '柱' in layer:
        return '建筑柱'
    if '窗' in layer or 'WINDOW' in layer.upper() or pattern == '玻璃':
        return '建筑门窗'
    if '汽车坡道' in layer:
        return '建筑车库坡道'
    return '建筑与配套参考'


def extract_pattern(entity, base=None):
    copied = entity.copy()
    if base:
        copied.transform(base.matrix44())
    anchor = next(path.from_hatch(copied)).start
    lines = []
    for line in copied.pattern.lines if copied.pattern else []:
        lines.append([line.angle, [line.base_point.x-anchor.x,line.base_point.y-anchor.y], list(line.offset), list(line.dash_length_items)])
    rgb = list(entity.rgb) if entity.rgb else None
    result = dict(name=entity.dxf.pattern_name,solid=bool(entity.dxf.solid_fill),color=entity.dxf.color,
                  rgb=rgb,pattern_type=copied.dxf.pattern_type,double=copied.dxf.pattern_double,
                  lines=lines,world_angle=copied.dxf.pattern_angle,world_scale=copied.dxf.pattern_scale)
    if entity.gradient:
        gradient = entity.gradient
        result['gradient'] = dict(name=gradient.name,color1=list(gradient.color1),color2=list(gradient.color2),
                                  rotation=gradient.rotation,centered=gradient.centered,one_color=gradient.one_color,tint=gradient.tint)
    return result


def build_hatch(
    layout,
    layer,
    info,
    outline,
    holes=(),
    angle=0,
    origin=(0, 0),
    preview=False,
    allow_solid=False,
    scale_factor=1.0,
):
    is_solid = bool(info.get('solid')) or 'gradient' in info
    if not allow_solid:
        if is_solid:
            raise ValueError(f"{info.get('name', 'SOLID')}: {PRESET_NAME}禁止 CAD 实心色块或渐变填充")
        if info.get('rgb'):
            raise ValueError(f"{info.get('name', 'HATCH')}: {PRESET_NAME}禁止 RGB 彩填")
    color = info['color'] if 1 <= info['color'] <= 255 else 8 if preview else 256
    entity = layout.add_hatch(dxfattribs={'layer': layer, 'color': color})
    if 'gradient' in info:
        gradient = info['gradient']
        entity.set_gradient(
            tuple(gradient['color1']),
            tuple(gradient['color2']),
            gradient['rotation'] + angle,
            gradient['centered'],
            gradient['one_color'],
            gradient['tint'],
            gradient['name'],
        )
    elif info['solid']:
        entity.set_solid_fill(color=color, style=0)
    else:
        origin_x, origin_y = origin
        tilt = math.radians(angle)
        sine, cosine = math.sin(tilt), math.cos(tilt)
        factor = float(scale_factor)

        def rotate(value):
            return ((value[0] * cosine - value[1] * sine) * factor, (value[0] * sine + value[1] * cosine) * factor)

        lines = []
        for heading, base, offset, dashes in info['lines']:
            bx, by = rotate(base)
            lines.append([
                (heading + angle) % 360,
                (bx + origin_x, by + origin_y),
                rotate(offset),
                [item * factor for item in dashes],
            ])
        entity.set_pattern_fill(
            info['name'],
            color=color,
            style=0,
            pattern_type=info['pattern_type'],
            double=info['double'],
            definition=lines,
        )
    if allow_solid and info.get('rgb'):
        entity.rgb = tuple(info['rgb'])
    entity.paths.add_polyline_path(outline, is_closed=True, flags=1)
    for ring in holes:
        entity.paths.add_polyline_path(ring, is_closed=True, flags=0)
    return entity


def patterns(source, target):
    ref = source.entitydb['115C9C']
    groups = defaultdict(list)
    for block in source.blocks:
        scope = ('site' if block.name.casefold()=='base9.14' else 'model' if block.name.casefold()=='*model_space'
                 else 'paper' if block.name.lower().startswith('*paper_space') else 'block')
        for entity in block.query('HATCH'):
            key = (scope,entity.dxf.layer,entity.dxf.pattern_name)
            groups[key].append((block.name,entity))
    result = []
    for n,(key,uses) in enumerate(sorted(groups.items()),1):
        scope, layer, name = key
        code = f'H{n:03}'
        role = category_for(scope,layer,name)
        profiles = defaultdict(list)
        for owner,entity in uses:
            pattern_lines = tuple(
                (round(line.angle % 360, 6), tuple(round(v, 7) for v in line.offset),
                 tuple(round(v, 7) for v in line.dash_length_items))
                for line in entity.pattern.lines
            ) if entity.pattern else ()
            profile = (round(entity.dxf.pattern_scale,9),round(entity.dxf.pattern_angle,7),
                       entity.dxf.solid_fill,entity.dxf.color,tuple(entity.rgb) if entity.rgb else None,
                       entity.dxf.pattern_double,pattern_lines,bool(entity.gradient))
            profiles[profile].append((owner,entity))
        variants = []
        for order, (profile,elements) in enumerate(sorted(profiles.items(),key=lambda item:(-len(item[1]),repr(item[0]))),1):
            owner, representative = elements[0]
            catalog_id = code if order==1 else f'{code}.{order:02}'
            record = dict(id=catalog_id,source_handle=representative.dxf.handle,source_scale=profile[0],source_angle=profile[1],
                          uses=[dict(handle=entity.dxf.handle,owner=block_name) for block_name,entity in elements])
            try:
                selected = extract_pattern(representative,ref if scope=='site' else None)
                record['pattern'] = selected
                record['template_mm'] = scope in ('model','site')
            except (ValueError,TypeError,NotImplementedError,StopIteration):
                record['template_mm'] = False
            if order==1 and 'pattern' in record:
                pat = record['pattern']
                if not pat.get('solid') and 'gradient' not in pat and not pat.get('rgb'):
                    hatch_block = target.blocks.new('HC09-' + code)
                    width, height = LEGEND_SIZES
                    outline = [(0, 0), (width, 0), (width, height), (0, height)]
                    hatch_block.add_lwpolyline(outline, close=True, dxfattribs={'color': 7})
                    patch = build_hatch(hatch_block, '0', pat, outline, preview=True, allow_solid=False)
                    tag(patch, code, representative.dxf.handle)
            variants.append(record)
        if layer=='YYY铺装装饰' and name=='300X600通缝':
            scope_use = '图示专用，缩放与标准板不同'
        elif scope in ('model','site') and role in LANDSCAPE_ROLES:
            scope_use = '景观可套用'
        else:
            scope_use = '按原用途查阅'
        result.append(dict(id=code,role=role,scope=scope,layer=layer,pattern_name=name,uses=len(uses),use=scope_use,variants=variants))
    flower_pat = flower_border_pattern()
    flower_block = target.blocks.new('HC09-' + FLOWER_HATCH_ID)
    width, height = LEGEND_SIZES
    outline = [(0, 0), (width, 0), (width, height), (0, height)]
    flower_block.add_lwpolyline(outline, close=True, dxfattribs={'color': FLOWER_COLOR_ACI})
    flower_patch = build_hatch(flower_block, '0', flower_pat, outline, preview=True, allow_solid=False)
    tag(flower_patch, FLOWER_HATCH_ID, 'TARCH_FLOWER_BED')
    result.append(dict(
        id=FLOWER_HATCH_ID,
        role='混合花境',
        scope='model',
        layer=LAYER_FLOWER,
        pattern_name=FLOWER_PATTERN_NAME,
        uses=26,
        use='景观可套用',
        variants=[dict(
            id=FLOWER_HATCH_ID,
            source_handle='TARCH_FLOWER_BED',
            source_scale=FLOWER_DEFAULT_SCALE,
            source_angle=0.0,
            uses=[],
            pattern=flower_pat,
            template_mm=True,
        )],
    ))
    return result


def draw_legend_table(
    layout,
    origin_xy,
    plant_items=(),
    surface_items=(),
    index=None,
    title='苗木及种植图例',
    row_height=7.0,
    symbol_size=4.6,
    text_height=2.5,
    title_height=3.4,
    name_col_x=8.5,
    qty_col_x=96.0,
    hatch_scale_factor=0.002,
):
    doc = layout.doc
    if index is None:
        index = json.loads(PRESET.read_text(encoding='utf-8'))
    plants_by_id = {row['id']: row for row in index['plant_rows']}
    groups_by_id = {v['id']: (g, v) for g in index['hatch_groups'] for v in g['variants']}
    ox, oy = float(origin_xy[0]), float(origin_xy[1])
    y = oy
    if title:
        annotation_text(layout, 'legend', title, (ox, y), title_height)
        y -= row_height * 1.15
    source_lib = None
    importer = None
    imported_blocks = {}
    try:
        for section_title, items in plant_items:
            if not items:
                continue
            if section_title:
                annotation_text(layout, 'legend', section_title, (ox, y), text_height * 1.15)
                y -= row_height * 0.95
            for item in items:
                code = item['id']
                block_name = item.get('block')
                if not block_name:
                    row = plants_by_id[code]
                    base_block = row['block']
                    if base_block not in doc.blocks:
                        if source_lib is None:
                            source_lib = ezdxf.readfile(LIBRARY)
                            importer = Importer(source_lib, doc)
                        if base_block not in imported_blocks:
                            imported_blocks[base_block] = importer.import_block(base_block)
                        base_block = imported_blocks[base_block]
                    species_label = item.get('species_label')
                    if species_label:
                        if importer is not None:
                            importer.finalize()
                            importer = None
                        block_name = build_custom_species_block(doc, base_block, species_label)
                    else:
                        block_name = base_block
                if importer is not None and block_name not in doc.blocks:
                    importer.finalize()
                    importer = None
                blk = doc.blocks[block_name]
                diam = block_crown_diameter_mm(blk)
                scale = symbol_size / diam if diam > 0 else 1.0
                layer_name, layer_color = PLANT_LAYER_BY_GROUP.get(code[0], (LAYER_ANNOTATION, ANNOTATION_COLOR_ACI))
                ensure_layer(doc, layer_name, layer_color)
                layout.add_blockref(
                    block_name,
                    (ox + symbol_size * 0.55, y + text_height * 0.5),
                    dxfattribs={'layer': layer_name, 'xscale': scale, 'yscale': scale, 'zscale': scale},
                )
                label_str = item.get('label') or f"{code} {plants_by_id[code]['name']}"
                annotation_text(layout, 'plant', label_str, (ox + name_col_x, y), text_height)
                if item.get('qty_text'):
                    annotation_text(layout, 'plant', str(item['qty_text']), (ox + qty_col_x, y), text_height)
                y -= row_height
            y -= row_height * 0.35
    finally:
        if importer is not None:
            importer.finalize()
    if surface_items:
        annotation_text(layout, 'legend', '草坪、花境与地被图例', (ox, y), text_height * 1.15)
        y -= row_height * 0.95
        sw_w = symbol_size * 1.25
        sw_h = max(text_height * 1.25, symbol_size * 0.72)
        for item in surface_items:
            kind = item.get('kind', 'groundcover')
            box_pts = [(ox, y), (ox + sw_w, y), (ox + sw_w, y + sw_h), (ox, y + sw_h)]
            if kind in ('lawn', 'flower', 'sunken_green', 'hatch'):
                fill_id = resolve_fill_id(item.get('fill_id') or kind)
                group, variant = groups_by_id[fill_id]
                pat = variant['pattern']
                layer_name = group['layer'] if group['layer'] in (LAYER_LAWN, LAYER_FLOWER, LAYER_SPONGE) else 'HC09-' + group['id']
                layer_color = pat['color'] if 1 <= int(pat['color']) <= 255 else 8
                ensure_layer(doc, layer_name, layer_color)
                layout.add_lwpolyline(box_pts, close=True, dxfattribs={'layer': layer_name, 'color': layer_color})
                build_hatch(
                    layout,
                    layer_name,
                    pat,
                    box_pts,
                    origin=(ox, y),
                    allow_solid=False,
                    scale_factor=float(item.get('hatch_scale_factor', hatch_scale_factor)),
                )
            else:
                draw_groundcover_boundary(
                    layout,
                    box_pts,
                    layer=LAYER_GROUNDCOVER,
                    color=GROUNDCOVER_COLOR_ACI,
                    effective_scale=float(item.get('zigzag_scale', 0.08 if sw_w < 50 else GROUNDCOVER_ZIGZAG_EFFECTIVE_SCALE)),
                    closed=True,
                )
            label_str = item.get('label') or item.get('name') or ''
            annotation_text(layout, 'ground', label_str, (ox + name_col_x, y), text_height)
            if item.get('qty_text'):
                annotation_text(layout, 'ground', str(item['qty_text']), (ox + qty_col_x, y), text_height)
            y -= row_height
    return y


def sample_board(doc, plants, fills):
    model = doc.modelspace()
    doc.header['$LTSCALE'] = 1000.0
    ensure_zigzag_linetype(doc)
    plant_groups = defaultdict(list)
    fill_groups = defaultdict(list)
    for row in plants:
        plant_groups[row['category']].append(row)
    for row in fills:
        fill_groups[row['role']].append(row)
    annotation_text(model, 'legend', f'{PRESET_DISPLAY_NAME}（纯线稿无填色）', (0, 11500), 1100)
    column_y = 0
    for category, rows in plant_groups.items():
        annotation_text(model, 'legend', category, (0, column_y + 5000), 730)
        group_key = rows[0]['id'][0]
        layer_name, layer_color = PLANT_LAYER_BY_GROUP.get(group_key, (LAYER_GROUNDCOVER, GROUNDCOVER_COLOR_ACI))
        layer = ensure_layer(doc, layer_name, layer_color)
        for idx, row in enumerate(rows):
            x, y = idx % 6 * 8900, column_y - (idx // 6) * 8600
            if 'block' in row:
                item = model.add_blockref(row['block'], (x + 2200, y), dxfattribs={'layer': layer})
                tag(item, row['id'], row['legend'])
            elif row['id'] == 'F01':
                model.add_blockref('HC09-' + FLOWER_HATCH_ID, (x, y - 1500), dxfattribs={'layer': ensure_layer(doc, LAYER_FLOWER, FLOWER_COLOR_ACI)})
            elif row['id'].startswith('L'):
                model.add_blockref('HC09-H036', (x, y - 1500), dxfattribs={'layer': ensure_layer(doc, LAYER_LAWN, 78)})
            else:
                box_pts = [(x, y - 1500), (x + 4200, y - 1500), (x + 4200, y + 1500), (x, y + 1500)]
                draw_groundcover_boundary(model, box_pts)
            annotation_text(model, 'legend', f"{row['id']} {row['name']}", (x, y - 3600), 410)
        column_y -= math.ceil(len(rows) / 6) * 8600 + 2100
    column_y = 0
    role_priority = {'草坪与屋面草坪': 0, '混合花境': 1, '海绵绿地': 2}
    for category, rows in sorted(
        fill_groups.items(),
        key=lambda entry: (role_priority.get(entry[0], 10 if entry[0] in LANDSCAPE_ROLES else 20), entry[0]),
    ):
        visible_rows = [row for row in rows if ('HC09-' + row['id']) in doc.blocks]
        if not visible_rows:
            continue
        annotation_text(model, 'legend', category, (61000, column_y + 4400), 730)
        for idx, row in enumerate(visible_rows):
            key = 'HC09-' + row['id']
            fill_layer = row['layer'] if row['layer'] in (LAYER_LAWN, LAYER_FLOWER, LAYER_SPONGE) else 'HC09-' + row['id']
            layer = ensure_layer(doc, fill_layer, 8)
            x, y = 61000 + idx % 9 * 7200, column_y - (idx // 9) * 6100
            model.add_blockref(key, (x, y), dxfattribs={'layer': layer})
            annotation_text(model, 'legend', f"{row['id']} {row['pattern_name']}", (x, y - 900), 360)
        column_y -= math.ceil(len(visible_rows) / 9) * 6100 + 4100
    doc.set_modelspace_vport(abs(column_y) + 18000, center=(61500, column_y / 2 + 2000))


def build(source_file, dwg):
    if digest(dwg)!=DWG_SHA:
        raise ValueError('Source DWG does not match the registered version')
    source = ezdxf.readfile(source_file)
    target = ezdxf.new('R2013',units=4)
    target.header['$LTSCALE'] = 1000.0
    target.appids.new(XDATA)
    ensure_text_style(target, SYMBOL_TEXT_STYLE, width=1.0)
    ensure_text_style(target, ANNOTATION_STYLE, width=ANNOTATION_WIDTH_FACTOR)
    ensure_zigzag_linetype(target)
    plants=plant_rows(source,target)
    fills=patterns(source,target)
    sample_board(target,plants,fills)
    target.saveas(LIBRARY)
    solid_primitives = [dict(owner=block.name,layer=entity.dxf.layer,handle=entity.dxf.handle,
                             category=category_for('block',entity.dxf.layer,'SOLID'))
                        for block in source.blocks for entity in block.query('SOLID TRACE MPOLYGON')]
    index = dict(
        preset=PRESET_ID,
        preset_id=PRESET_ID,
        name=PRESET_NAME,
        display_name=PRESET_DISPLAY_NAME,
        aliases=list(PRESET_ALIASES),
        no_solid_color_fill=NO_SOLID_COLOR_FILL,
        source='划船社区/09地块绿化施工图.dwg',
        dwg_sha256=DWG_SHA,
        source_dxf_sha256=digest(source_file),
        source_base_insert='115C9C',
        model_unit='mm',
        layers=dict(
            upper_tree=PLANT_LAYER_BY_GROUP['T'][0],
            mid_tree=PLANT_LAYER_BY_GROUP['M'][0],
            shrub_ball=PLANT_LAYER_BY_GROUP['B'][0],
            lawn=LAYER_LAWN,
            flower_border=LAYER_FLOWER,
            groundcover=LAYER_GROUNDCOVER,
            sunken_green=LAYER_SPONGE,
            annotation=LAYER_ANNOTATION,
        ),
        fill_aliases=FILL_ALIASES,
        groundcover_line=dict(
            layer=LAYER_GROUNDCOVER,
            color=GROUNDCOVER_COLOR_ACI,
            linetype='ZIGZAG',
            effective_scale=GROUNDCOVER_ZIGZAG_EFFECTIVE_SCALE,
            solid_fill=False,
        ),
        plant_rows=plants,
        hatch_groups=fills,
        solid_primitives=solid_primitives,
        annotation={
            'layer': LAYER_ANNOTATION,
            'color_aci': ANNOTATION_COLOR_ACI,
            'text_style': ANNOTATION_STYLE,
            'symbol_text_style': SYMBOL_TEXT_STYLE,
            'font': 'SIMPLEX + GBCBIG',
            'width_factor': ANNOTATION_WIDTH_FACTOR,
            'leader_style': 'anchor_dot_angled_shelf',
            'default_plot_scale': 300,
            'point_plant_external_leader_default': False,
            'styles': ANNOTATIONS,
        },
    )
    PRESET.write_text(json.dumps(index,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    print(json.dumps(dict(plant_rows=len(plants),blocks=sum('block' in p for p in plants),
                          fills=len(fills),original_hatches=sum(r['uses'] for r in fills),
                          pattern_names=len({r['pattern_name'] for r in fills}),
                          exact_profiles=sum(len(r['variants']) for r in fills),
                          copyable_groups=sum(r['use']=='景观可套用' for r in fills)),ensure_ascii=False))


def boundary(doc, key):
    from shapely.geometry import Polygon
    entity=doc.entitydb.get(key)
    if entity is None or entity.dxftype()!='LWPOLYLINE' or not entity.closed or entity.dxf.owner!=doc.modelspace().layout_key:
        raise ValueError(f'{key}: expected a closed model-space LWPOLYLINE')
    if tuple(entity.dxf.extrusion)!=(0,0,1) or abs(entity.dxf.elevation)>1e-8:
        raise ValueError(f'{key}: boundary must lie on model XY')
    raw=[tuple(point) for point in entity.get_points('xyb')]
    polygon=Polygon([(point.x,point.y) for point in path.make_path(entity).flattening(.2)])
    if not polygon.is_valid or polygon.area<=0:
        raise ValueError(f'{key}: invalid closed boundary')
    return raw,polygon


def apply(source, output, instructions):
    if output.exists() or source.resolve()==output.resolve():
        raise FileExistsError(output)
    index=load_planting_preset(instructions.get('preset'))
    doc=ezdxf.readfile(source)
    if doc.units!=4:
        raise ValueError('Input DXF must declare millimetres (INSUNITS=4)')
    if XDATA not in doc.appids:
        doc.appids.new(XDATA)
    ensure_text_style(doc, SYMBOL_TEXT_STYLE, width=1.0)
    ensure_text_style(doc, ANNOTATION_STYLE, width=ANNOTATION_WIDTH_FACTOR)
    groups={variant['id']:(group,variant) for group in index['hatch_groups'] for variant in group['variants']}
    plants={row['id']:row for row in index['plant_rows'] if 'block' in row}
    source_library=ezdxf.readfile(LIBRARY)
    importer=Importer(source_library,doc)
    names={}
    plot_scale = float(instructions.get('plot_scale',300))
    if not math.isfinite(plot_scale) or plot_scale<=0:
        raise ValueError('Invalid plot scale')
    annotate = instructions.get('annotations',True)
    for operation in instructions.get('plants',[]):
        key=operation['id']
        if key not in names:
            names[key]=importer.import_block(plants[key]['block'])
    importer.finalize()
    for operation in instructions.get('plants', []):
        key = operation['id']
        block_name = names[key]
        species_label = operation.get('species_label')
        if species_label:
            block_name = build_custom_species_block(doc, block_name, species_label)
        position=operation['xy_mm']
        factor=float(operation.get('scale',1))
        angle=float(operation.get('rotation',0))
        if len(position)!=2 or factor<=0 or not all(map(math.isfinite,[*position,factor,angle])):
            raise ValueError(f'{key}: invalid placement')
        default_layer, default_color = PLANT_LAYER_BY_GROUP.get(key[0], ('01-上层乔木', 3))
        plant_layer = ensure_layer(doc, operation.get('layer', default_layer), default_color)
        entity=doc.modelspace().add_blockref(block_name,position,dxfattribs={'layer':plant_layer,'rotation':angle,'xscale':factor,'yscale':factor,'zscale':factor})
        tag(entity,key,plants[key]['legend'])
        plant_anno = operation.get('annotation', False)
        if annotate and plant_anno:
            display_name = species_label or plants[key]['name']
            label(doc.modelspace(), 'plant', format_annotation_text('plant', display_name), position, plant_anno, plot_scale)
    for operation in instructions.get('fills',[]):
        resolved_id = resolve_fill_id(operation['id'])
        group, profile = groups[resolved_id]
        if not profile['template_mm'] or group['use']!='景观可套用':
            raise ValueError(f"{profile['id']}: retained for source-context reference")
        outline,poly=boundary(doc,operation['boundary'])
        openings=[boundary(doc,handle) for handle in operation.get('holes',[])]
        if any(not poly.contains_properly(other) for _,other in openings) or any(a.intersects(b) for i,(_,a) in enumerate(openings) for _,b in openings[i+1:]):
            raise ValueError(f"{operation['boundary']}: intersects invalid or overlapping holes")
        if group['id'] == 'H036':
            layer = ensure_layer(doc, operation.get('layer', LAYER_LAWN), 78)
        elif group['id'] == FLOWER_HATCH_ID:
            layer = ensure_layer(doc, operation.get('layer', LAYER_FLOWER), FLOWER_COLOR_ACI)
        elif group['id'] == 'H038':
            layer = ensure_layer(doc, operation.get('layer', LAYER_SPONGE), 5)
        else:
            layer = ensure_layer(doc, operation.get('layer', 'HC09-' + group['id']), 8)
        angle=float(operation.get('rotation_delta',0))
        origin=operation.get('anchor_mm',outline[0][:2])
        if len(origin)!=2 or not all(map(math.isfinite,[*origin,angle])):
            raise ValueError(f"{profile['id']}: invalid pattern orientation or anchor")
        item = build_hatch(
            doc.modelspace(),
            layer,
            profile['pattern'],
            outline,
            [raw for raw, _ in openings],
            angle,
            origin,
            allow_solid=False,
            scale_factor=float(operation.get('scale_factor', 1.0)),
        )
        tag(item,profile['id'],profile['source_handle'])
        if annotate:
            from shapely import union_all
            visible = poly.difference(union_all([shape for _,shape in openings])) if openings else poly
            anchor = tuple(visible.representative_point().coords[0])
            area = visible.area/1e6
            if group['id'] == 'H036':
                kind = 'lawn'
                default_name = '屋面草坪' if profile['id'] == 'H036.02' else '草坪'
                text = format_annotation_text('lawn', operation.get('name', default_name), area)
            elif group['id'] == FLOWER_HATCH_ID:
                kind = 'flower'
                text = format_annotation_text('flower', operation.get('name', '花境'), area)
            elif group['id'] == 'H038':
                kind = 'ground'
                text = format_annotation_text('ground', operation.get('name', '下凹绿地'), area)
            else:
                kind = 'paving'
                text = format_annotation_text('paving', operation.get('name', group['pattern_name']))
            label(doc.modelspace(), kind, text, anchor, operation.get('annotation'), plot_scale)
    for operation in instructions.get('groundcovers', []):
        if 'boundary' in operation:
            outline, poly = boundary(doc, operation['boundary'])
            openings = [boundary(doc, handle) for handle in operation.get('holes', [])]
            pts = outline
        else:
            from shapely.geometry import Polygon
            pts = [tuple(pt) for pt in operation['points_mm']]
            poly = Polygon([(pt[0], pt[1]) for pt in pts])
            openings = []
        draw_groundcover_boundary(
            doc.modelspace(),
            pts,
            layer=operation.get('layer', LAYER_GROUNDCOVER),
            color=int(operation.get('color', GROUNDCOVER_COLOR_ACI)),
            effective_scale=float(operation.get('effective_scale', GROUNDCOVER_ZIGZAG_EFFECTIVE_SCALE)),
            closed=True,
            xdata=(operation.get('id', 'GC'), operation.get('name', '地被')),
        )
        for hole_raw, _ in openings:
            draw_groundcover_boundary(
                doc.modelspace(),
                hole_raw,
                layer=operation.get('layer', LAYER_GROUNDCOVER),
                color=int(operation.get('color', GROUNDCOVER_COLOR_ACI)),
                effective_scale=float(operation.get('effective_scale', GROUNDCOVER_ZIGZAG_EFFECTIVE_SCALE)),
                closed=True,
            )
        if annotate:
            from shapely import union_all
            visible = poly.difference(union_all([shape for _, shape in openings])) if openings else poly
            anchor = tuple(visible.representative_point().coords[0])
            area = visible.area / 1e6
            gc_name = operation.get('name', '地被')
            label(
                doc.modelspace(),
                'groundcover',
                format_annotation_text('groundcover', gc_name, area),
                anchor,
                operation.get('annotation'),
                plot_scale,
            )
    verify_linework(doc)
    with output.open('x',encoding='utf-8',newline='') as stream:
        doc.write(stream)


def main():
    parser=argparse.ArgumentParser(description=f'{PRESET_DISPLAY_NAME}工具')
    sub=parser.add_subparsers(dest='command',required=True)
    rebuild=sub.add_parser('build')
    rebuild.add_argument('source_dxf',type=Path)
    rebuild.add_argument('source_dwg',type=Path)
    use=sub.add_parser('apply')
    use.add_argument('input',type=Path)
    use.add_argument('instructions',type=Path)
    use.add_argument('output',type=Path)
    args=parser.parse_args()
    if args.command=='build':
        build(args.source_dxf,args.source_dwg)
    else:
        apply(args.input,args.output,json.loads(args.instructions.read_text(encoding='utf-8-sig')))


if __name__=='__main__':
    main()

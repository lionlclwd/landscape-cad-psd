"""Read the Shanghai Yuntu drafting library and create clean, editable CAD sheets."""

import argparse
import hashlib
import io
import json
import math
import sys
from pathlib import Path
from zipfile import ZipFile

import ezdxf
from ezdxf.enums import TextEntityAlignment
from ezdxf.lldxf.const import VSF_LOCK_ZOOM, VSF_TURN_VIEWPORT_OFF
from ezdxf.math import Vec2


PRESET_ID = 'shimao-yuntu'
LIBRARY = Path(__file__).resolve().parents[1] / 'assets' / 'shimao-yuntu.zip'


def catalog():
    with ZipFile(LIBRARY) as bundle:
        return json.loads(bundle.read('catalog.json'))['files']


def profile(key):
    if key not in catalog():
        raise ValueError('先按专业及图名选定唯一 YT 编号')
    with ZipFile(LIBRARY) as bundle:
        return json.loads(bundle.read(key + '.json'))


def resources(key):
    record = profile(key)
    with ZipFile(LIBRARY) as bundle:
        payload = bundle.read(key + '.dxf')
    if hashlib.sha256(payload).hexdigest() != record['seed_sha256']:
        raise ValueError(f'{key} 样式资源版本不符')
    with io.TextIOWrapper(io.BytesIO(payload), encoding='utf8') as stream:
        doc = ezdxf.read(stream)
    for order in doc.objects.query('SORTENTSTABLE'):
        owner = doc.entitydb.get(order.dxf.owner)
        block = doc.entitydb.get(owner.dxf.owner) if owner else None
        if block and block.dxftype()=='BLOCK_RECORD' and not order.table and owner.get('ACAD_SORTENTS') is order:
            order.dxf.block_record_handle = block.dxf.handle
    for block in doc.blocks:
        for hatch in block.query('HATCH'):
            if hatch.dxf.associative and any(not path.source_boundary_objects or any(
                    not doc.entitydb.get(ref) or doc.entitydb[ref].dxf.owner != hatch.dxf.owner
                    for ref in path.source_boundary_objects) for path in hatch.paths):
                hatch.remove_association()
    used = {layer.dxf.linetype for layer in doc.layers}
    used.update(item.dxf.get('linetype','BYLAYER') for block in doc.blocks for item in block)
    if '220' in doc.linetypes and '220' not in used and 'ssaaa.shx' in doc.styles.shx_files:
        doc.linetypes.remove('220')
        shape = doc.styles.shx_files['ssaaa.shx']
        if not any(tag.code == 340 and tag.value == shape.dxf.handle for line in doc.linetypes for tag in line.pattern_tags.tags):
            doc.styles.shx_files.pop('ssaaa.shx')
    return doc


def sheet(record, handle):
    selected = [(layout, frame) for layout in record['layouts'][1:]
                for frame in layout['frames'] if frame['handle'] == handle]
    if len(selected) != 1:
        raise ValueError('请使用本图纸空间内的图框 INSERT 句柄')
    layout, frame = selected[0]
    ref = record['xref_id'].get(frame['name'])
    angle = frame['rotation']
    if not ref or angle not in (0,270) or frame['xscale'] != 1 or frame['yscale'] != 1:
        raise ValueError('缺少同专业图框或存在未核旋转、缩放，需按原图人工套版')
    master = profile(ref)
    offset = Vec2(frame['insert']) - Vec2(frame['base_point']).rotate_deg(angle)
    anchor = offset + Vec2(233.9148585,441.5863902).rotate_deg(angle)
    borders = [entry['box'] for entry in layout['borders'] if entry['layer'] == 'PUB_TITLE'
               and abs(entry['box'][0 if angle else 2] - anchor.x) < .01
               and abs(entry['box'][1] - anchor.y) < .01]
    if not borders:
        for entry in master['layouts'][0]['borders']:
            first = offset + Vec2(entry['box'][:2]).rotate_deg(angle)
            last = offset + Vec2(entry['box'][2:]).rotate_deg(angle)
            borders.append([min(first.x,last.x), min(first.y,last.y), max(first.x,last.x), max(first.y,last.y)])
    if len(borders) != 1:
        raise ValueError('无法唯一确定实尺内框，不按 XCA 文件名或默认纸张猜幅面')
    left, bottom, right, top = borders[0]

    def inside(item):
        if 'center' not in item:
            return False
        east, north = item['center']
        return left < east < right and bottom < north < top

    views = [item for item in layout['views'] if inside(item)]
    if bool(views)==bool(frame.get('paper_only')) or any(item['clipped'] or item['scale']<=0 for item in views):
        raise ValueError('视口与原稿页型不符或有特殊裁剪，需原生复核')
    return dict(layout=layout['name'], frame=frame, master=ref, offset=offset,
                origin=Vec2(left-5, bottom-5), size=(round(right-left+10, 4), round(top-bottom+10, 4)),
                views=views, titles=[item for item in layout['titles'] if inside(item)], plot=layout['plot'])


def add_frame(doc, paper, plan):
    source = resources(plan['master'])
    name = plan['frame']['name']
    block = doc.blocks.new(name)
    for entity in source.modelspace().query('LWPOLYLINE'):
        points = entity.get_points('xy')
        if max(point[0] for point in points) - min(point[0] for point in points) < 300:
            block.add_foreign_entity(entity)
    record = profile(plan['master'])
    if 'margin' in record:
        block.add_line(record['margin']['start'],record['margin']['end'])
    for label in record['labels']:
        style = label['style']
        if style not in doc.styles:
            original = source.styles.get(style)
            attrs = {key:getattr(original.dxf,key) for key in ('font','bigfont','height','width','oblique')}
            copied = doc.styles.new(style,dxfattribs=attrs)
            family,italic,bold = original.get_extended_font_data()
            if family:
                copied.set_extended_font_data(family,italic=italic,bold=bold)
        text = block.add_text(label['text'], height=label['height'],
                              dxfattribs={'style':style, 'width':label['width']})
        if not label['text'].isascii():
            left, bottom, right, _ = label['box']
            text.set_placement((left,bottom), (right,bottom), align=TextEntityAlignment.FIT)
        else:
            text.set_placement(label['center'], align=TextEntityAlignment.MIDDLE_CENTER)
    paper.add_blockref(name, plan['offset']-plan['origin'],
                       dxfattribs={'layer':plan['frame']['layer'],'rotation':plan['frame']['rotation']})
    width, height = plan['size']
    border = [(5,5), (width-5,5), (width-5,height-5), (5,height-5)]
    layer = 'PUB_TITLE' if 'PUB_TITLE' in doc.layers else '0'
    paper.add_lwpolyline(border, close=True, dxfattribs={'layer':layer})


def add_title(paper, title, origin):
    if title['name'] not in paper.doc.blocks:
        raise ValueError('图名块为专项变体，请按原图套用，不自动代换')
    insert = paper.add_blockref(title['name'], Vec2(title['insert'])-origin, dxfattribs=title['placement'])
    for label in title['label']:
        attrs = dict(label)
        tag = attrs.pop('tag')
        anchor = Vec2(attrs.pop('insert')) - origin
        attrs['align_point'] = Vec2(attrs['align_point']) - origin
        value = title['values'].get(tag, '') if tag in ('Z','SCALE') else ''
        insert.add_attrib(tag, value, anchor, dxfattribs=attrs)
    if 'line' in title:
        line = title['line']
        paper.add_line(Vec2(line['start'])-origin, Vec2(line['end'])-origin, dxfattribs={'layer':line['layer']})


def template(key, handle=None):
    record = profile(key)
    doc = resources(key)
    if not handle:
        return doc
    plan = sheet(record, handle)
    doc.units = 4
    paper = doc.layout()
    paper.page_setup(size=plan['size'], scale=(1,1), units='mm')
    doc.header['$TILEMODE'] = 0
    paper.main_viewport().dxf.layer = '0'
    paper.dxf.current_style_sheet = plan['plot']['current_style_sheet']
    add_frame(doc, paper, plan)
    for index, item in enumerate(plan['views'], 2):
        vp = paper.add_viewport(Vec2(item['center'])-plan['origin'], (item['width'],item['height']),
                                (0,0), item['height']*item['scale'], status=index if item['status'] else 0)
        vp.dxf.id = index
        vp.dxf.layer = item['layer']
        vp.dxf.view_twist_angle = item['view_twist_angle']
        vp.dxf.flags = item['flags']
        vp.frozen_layers = [name for name in item['frozen'] if name in doc.layers]
    for title in plan['titles']:
        add_title(paper, title, plan['origin'])
    return doc


def normalized(value):
    if isinstance(value, float):
        return round(value, 9)
    if isinstance(value, str):
        return value.casefold()
    return value


def signature(doc):
    result = {'header':{key:doc.header.get('$'+key) for key in ('INSUNITS','LTSCALE','PSLTSCALE','MEASUREMENT')}}
    for table, fields in [('layers','color true_color lineweight linetype plot flags'),
                          ('styles','height width oblique'),
                          ('dimstyles','dimtxt dimtxsty dimrnd dimscale dimblk dimlfac dimasz dimdec dimexe dimexo dimgap dimclrt')]:
        result[table] = {row.dxf.name.casefold():tuple(normalized(getattr(row.dxf,field)) for field in fields.split())
                         for row in getattr(doc,table) if row.dxf.name}
    for style in doc.styles:
        if style.dxf.name:
            family, italic, bold = style.get_extended_font_data()
            result['styles'][style.dxf.name.casefold()] += ((family or style.dxf.font).casefold(),
                                                           style.dxf.bigfont.casefold(), italic, bold)
    result['linetypes'] = {}
    for line in doc.linetypes:
        values = []
        for tag in line.pattern_tags.tags:
            value = tag.value
            if tag.code == 340:
                style = doc.entitydb.get(value)
                if not style or style.dxftype() != 'STYLE':
                    raise ValueError(f'{line.dxf.name} 缺形文件样式引用')
                family = style.get_extended_font_data()[0]
                value = (style.dxf.name.casefold(), (family or style.dxf.font).casefold())
            values.append((tag.code,value if tag.code==9 else normalized(value)))
        result['linetypes'][line.dxf.name.casefold()] = values
    return result


def paper_info(layout):
    views = [(item.dxf.layer, round(1/item.get_scale(),4) if item.get_scale() else 0, round(item.dxf.view_twist_angle,5),
              round(item.dxf.center.x,4), round(item.dxf.center.y,4), item.dxf.status!=0,
              round(item.dxf.width,4), round(item.dxf.height,4), tuple(sorted(item.frozen_layers)),
              item.dxf.flags & (VSF_LOCK_ZOOM | VSF_TURN_VIEWPORT_OFF))
             for item in layout.query('VIEWPORT') if item.dxf.id>1]
    marks = [(item.dxf.name, round(item.dxf.insert.x,4), round(item.dxf.insert.y,4),
              item.dxf.layer, normalized(item.dxf.rotation),normalized(item.dxf.xscale),normalized(item.dxf.yscale),
              sorted((label.dxf.tag, label.dxf.style, normalized(label.dxf.height), normalized(label.dxf.width),
                      round(label.dxf.align_point.x,4),round(label.dxf.align_point.y,4),
                      label.dxf.text if label.dxf.tag=='SCALE' else '') for label in item.attribs))
             for item in layout.query('INSERT') if item.dxf.name.startswith('XCA') or '图名' in item.dxf.name]
    borders = [(item.dxf.layer,tuple((round(point[0],4),round(point[1],4)) for point in item.get_points('xy')))
               for item in layout.query('LWPOLYLINE') if item.closed and len(item)==4 and Vec2(item[0][:2]).isclose((5,5))]
    return dict(views=sorted(views), marks=sorted(marks), borders=sorted(borders),
                paper=(layout.dxf.paper_width, layout.dxf.paper_height,layout.dxf.plot_paper_units,
                       layout.dxf.scale_numerator,layout.dxf.scale_denominator,normalized(layout.dxf.current_style_sheet)))


def dimension_scales(dim, layout):
    points = (dim.dxf.defpoint2,dim.dxf.defpoint3)
    scales, matching = set(), set()
    for item in layout.query('VIEWPORT'):
        if item.dxf.id<=1 or item.get_scale()<=0:
            continue
        scale = 1/item.get_scale()
        scales.add(scale)
        if all(abs(point.x-item.dxf.center.x)<=item.dxf.width/2+.001 and
               abs(point.y-item.dxf.center.y)<=item.dxf.height/2+.001 for point in points):
            matching.add(scale)
    return matching or scales


def check(doc, key, handle=None):
    expected = template(key, handle)
    actual = signature(doc)
    errors = [f'{table}:{name}' for table, rows in signature(expected).items()
              for name,value in rows.items() if actual[table].get(name) != value]
    for order in doc.objects.query('SORTENTSTABLE'):
        owner = doc.entitydb.get(order.dxf.owner)
        block = doc.entitydb.get(order.dxf.block_record_handle)
        if not owner or not block or block.dxftype()!='BLOCK_RECORD' or block.dxf.handle!=owner.dxf.owner:
            errors.append(f'{order.dxf.handle} 绘图顺序表引用失效')
    if key in ('YT78','YT79'):
        height = 700 if key=='YT78' else 560
        for ent in doc.modelspace().query('MTEXT'):
            if ent.dxf.layer.endswith('标注') and ent.dxf.layer.startswith('0-'):
                if ent.dxf.style != '_KCYD_DIM' or not math.isclose(ent.dxf.char_height,height):
                    errors.append(f'{ent.dxf.handle} 植物模型标注样式或字高与母图不符')
        if key=='YT79':
            for ent in doc.modelspace().query('LWPOLYLINE[layer=="0-bush"]'):
                if ent.dxf.linetype.upper()!='ZIGZAG' or not math.isclose(ent.dxf.ltscale,.1) or ent.dxf.color!=256:
                    errors.append(f'{ent.dxf.handle} 灌木线须核实体 ZIGZAG、0.1 倍率及随层色')
    if handle:
        if not doc.layout().main_viewport() or doc.layout().main_viewport().dxf.layer != '0':
            errors.append('主视口必须在 0 层')
        original, saved = paper_info(expected.layout()), paper_info(doc.layout())
        errors.extend(field for field in original if saved[field]!=original[field])
        layout = expected.layout()
        for dim in doc.layout().query('DIMENSION'):
            if dim.dxf.dimstyle in ('daohe','vertu') and dim.dimtype in (0,1):
                factor = abs(dim.override().get('dimlfac'))
                if not any(math.isclose(factor,scale,rel_tol=1e-5) for scale in dimension_scales(dim,layout)):
                    errors.append(f'{dim.dxf.handle} 尺寸倍率与本幅视口不符')
                if dim.dxf.text.strip().replace('.','',1).isdigit():
                    errors.append(f'{dim.dxf.handle} 尺寸被手填数字覆盖，须复量')
    audit = doc.audit()
    if audit.errors or audit.fixes:
        errors.append(f'DXF audit: {len(audit.errors)} errors, {len(audit.fixes)} fixes')
    return errors


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['find','show','new','check'])
    parser.add_argument('key', nargs='?', default='')
    parser.add_argument('--frame', help='Original paper space XCA insert handle')
    parser.add_argument('--dxf', type=Path)
    args = parser.parse_args()
    if args.action=='find':
        return {key:row['file'] for key,row in catalog().items()
                if args.key.casefold() in ' '.join([key, row['file'], *row['titles']]).casefold()}
    record = profile(args.key)
    if args.action=='show':
        return sheet(record,args.frame) if args.frame else record
    if not args.dxf or args.dxf.suffix.lower()!='.dxf':
        raise ValueError('须用 --dxf 指定 DXF 文件')
    if args.action=='new':
        doc = template(args.key,args.frame)
        with args.dxf.open('x',encoding='utf8') as stream:
            doc.write(stream)
    errors = check(ezdxf.readfile(args.dxf),args.key,args.frame)
    pending = ['原图框签栏和字体、外参、天正对象、打印样式及实际出图须原生复核']
    if args.frame:
        plan = sheet(record,args.frame)
        if plan['frame'].get('paper_only'):
            pending.append(plan['frame']['paper_only']+'：仅生成原纸空间框和可读标题，需补本项目内容，不增设比例视口')
        else:
            pending.append('新图按毫米建模；视口对准原点，须重新定位并填写本项目图名、图号')
        if not profile(plan['master'])['labels']:
            pending.append('该专业图签仅提取可读线框，须回原框核补文字')
        if any('|' in name for view in plan['views'] for name in view['frozen']):
            pending.append('挂接新项目外参后，逐视口重映射原冻结层')
    return dict(status='mismatch' if errors else 'style_checks_only', source=record['file'], frame=args.frame,
                dxf=str(args.dxf), differences=errors, pending=pending)


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf8')
    try:
        result = run()
        print(json.dumps(result,ensure_ascii=False,indent=2,default=list))
        sys.exit(1 if result.get('differences') else 0)
    except (KeyError, ValueError, OSError, ezdxf.DXFError) as exc:
        print(json.dumps({'status':'error','error':str(exc)},ensure_ascii=False))
        sys.exit(1)

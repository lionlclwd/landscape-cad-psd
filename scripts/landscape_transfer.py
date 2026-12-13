"""Place reviewed reference modules on a separate, measured DXF and verify the saved geometry."""
import hashlib
import json
import math
import shutil
import tempfile
from pathlib import Path

import ezdxf
import numpy as np
from PIL import Image, ImageOps
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from cad_scope import frame_regions
from outer_shrub_curve import sample_ring


ROLES = {'path': ('园路', 8), 'deck': ('平台', 32), 'water': ('水景', 151),
         'lawn': ('草坪', 82), 'bed': ('地被', 94), 'seat': ('坐凳', 31),
         'tree': ('乔木示意', 96), 'paving': ('铺装', 9)}
METRES = {4: .001, 5: .01, 6: 1., 1: .0254, 2: .3048}
APP = 'LANDSCAPE_TRANSFER'
EPS = 1e-6


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fields(spec, required, optional=()):
    require(isinstance(spec, dict), '简报项须为对象')
    missing = set(required) - spec.keys()
    extra = spec.keys() - set(required) - set(optional)
    require(not missing and not extra, f'简报字段缺少 {sorted(missing)}，不支持 {sorted(extra)}')


def positive(value):
    require(type(value) in (int, float) and math.isfinite(value) and value > 0, '尺寸须为正有限数')
    return float(value)


def coordinates(values, count=None):
    points = np.asarray(values, dtype=float)
    require(points.ndim == 2 and points.shape[1] == 2 and len(points) >= 2 and
            (count is None or len(points) == count) and np.isfinite(points).all(), '需要有限二维米制点组')
    return points


def frame(axis):
    origin, end = coordinates(axis, 2)
    length = np.linalg.norm(end - origin)
    require(length > .001, '锚点重合或基线过短')
    along, rise = (end - origin) / length
    return origin, np.array([[along, rise], [-rise, along]]), float(length)


def read_plan(path, spec):
    require(path.suffix.lower() == '.dxf', 'DWG 请先转换为可回读 DXF，不在原文件上操作')
    doc = ezdxf.readfile(path)
    require(doc.dxfversion >= 'AC1015', '请先另存为 AutoCAD 2000 或以上 DXF')
    units = doc.units
    if 'unit_code' in spec:
        require(type(spec['unit_code']) is int and units in (0, spec['unit_code']) and spec.get('unit_basis', '').strip(), '单位冲突或未记录实尺复核依据')
        units = spec['unit_code']
    require(units in METRES, '单位未知，请核实已知长度后给 unit_code 与 unit_basis')
    return doc, METRES[units]


def image_evidence(path, spec):
    with Image.open(path) as raw:
        image = ImageOps.exif_transpose(raw).convert('RGB')
    require(min(image.size) >= 96, '参考图过小，无法可靠复核')
    require(spec['view'] in ('perspective', 'aerial', 'plan', 'detail'), '先判定效果图视角')
    regions = spec['regions']
    require(isinstance(regions, dict) and regions, '需要目视核读效果图并登记可见区域')
    evidence = {}
    for name, region in regions.items():
        fields(region, ['box', 'seen', 'adapt'])
        left, top, right, bottom = region['box']
        require(0 <= left < right <= 1 and 0 <= top < bottom <= 1 and name.strip() and
                region['seen'].strip() and region['adapt'].strip(), '图像区域、所见与迁移依据须齐全')
        pixels = [round(value * span) for value, span in zip(region['box'], image.size * 2)]
        patch = image.crop(pixels)
        require(min(patch.size) >= 5, f'{name} 取样过小')
        patch.thumbnail((240, 240))
        colors = np.asarray(patch).reshape(-1, 3)
        evidence[name] = dict(region, median_rgb=np.median(colors, axis=0).astype(int).tolist(), pixels=pixels)
    return dict(view=spec['view'], size_px=image.size, regions=evidence, dimensions='仅取自目标底图与方案参数，不按像素测距')


def native(entity, unit):
    require(entity is not None and entity.dxf.owner == entity.doc.modelspace().block_record_handle, '图元不在模型空间')
    require(entity.dxftype() in ('LWPOLYLINE', 'CIRCLE') and tuple(entity.dxf.extrusion) == (0., 0., 1.),
            '迁移图元须为正法向的闭合轻量多段线或圆；请先在副本整理轮廓')
    if entity.dxftype() == 'CIRCLE':
        require(abs(entity.dxf.center.z) < EPS, '图元须投影到已确认的设计平面')
        return np.array([[entity.dxf.center.x, entity.dxf.center.y, entity.dxf.radius]]) * unit
    require(entity.closed and abs(entity.dxf.elevation) < EPS and not entity.has_width, '拒绝开口、多段线线宽或未投影对象')
    return np.array(entity.get_points('xyb')) * [unit, unit, 1.]


def region(vertices):
    require(np.isfinite(vertices).all(), '存在非法坐标')
    if len(vertices) == 1:
        return Point(vertices[0, :2]).buffer(positive(float(vertices[0, 2])), quad_segs=256)
    require(len(vertices) >= 2 and np.min(np.linalg.norm(np.roll(vertices[:, :2], 1, axis=0) - vertices[:, :2], axis=1)) > EPS,
            '重复顶点、重复闭合或退化轮廓')
    result = Polygon(sample_ring(vertices, .00005))
    require(result.is_valid and result.area > EPS, '轮廓自交或无有效面积')
    return result


def band(axis, width, sagitta):
    origin, rotation, span = frame(axis)
    half = positive(width) / 2
    require(math.isfinite(sagitta) and abs(sagitta) <= span / 2, '单段弓高不可超过半弦，回折请拆段')
    bulge = -2 * sagitta / span
    angle = 2 * math.atan(bulge)
    require(not bulge or half < span / (2 * abs(math.sin(angle))), '带宽超过内侧转弯半径')
    normals = np.array([[math.sin(angle), math.cos(angle)], [-math.sin(angle), math.cos(angle)]]) * half
    base = np.array([[0., 0.], [span, 0.]])
    sides = np.vstack((base + normals, (base - normals)[::-1]))
    return np.column_stack((sides @ rotation + origin, [bulge, 0., -bulge, 0.]))


def draw_spec(spec):
    if 'band' in spec:
        fields(spec, ['band'])
        definition = spec['band']
        fields(definition, ['axis_m', 'width_m'], ['sagitta_m'])
        return band(definition['axis_m'], definition['width_m'], definition.get('sagitta_m', 0.))
    if 'circle_m' in spec:
        fields(spec, ['circle_m'])
        vertices = np.array([spec['circle_m']], dtype=float)
        require(vertices.shape == (1, 3), '圆使用 [横坐标,纵坐标,半径]')
        return vertices
    fields(spec, ['xyb_m'])
    vertices = np.asarray(spec['xyb_m'], dtype=float)
    require(vertices.ndim == 2 and vertices.shape[1] == 3 and len(vertices) >= 2, 'xyb_m 需要至少两行 [横坐标,纵坐标,凸度]')
    return vertices


def transform(vertices, source, target, ratio):
    moved = vertices.copy()
    moved[:, :2] = (vertices[:, :2] - source[0]) @ source[1].T * ratio @ target[1] + target[0]
    if len(moved) == 1:
        moved[0, 2] *= ratio
    return moved


def place(module, source_doc, unit, proof):
    fields(module, ['name', 'target_axis_m', 'items'], ['source_axis_m', 'fit'])
    target = frame(module['target_axis_m'])
    origin = frame([[0, 0], [1, 0]])
    from_cad = 'source_axis_m' in module
    require(module['name'].strip() and module['items'], '模块需要名称与对象')
    if from_cad:
        require(source_doc is not None and module.get('fit') in ('rigid', 'uniform'), 'CAD 单元须指定 rigid 或 uniform')
        origin = frame(module['source_axis_m'])
    else:
        require('fit' not in module, '重建设计按目标实尺落图，不使用缩放')
    ratio = target[2] / origin[2] if module.get('fit') == 'uniform' else 1.
    for item in module['items']:
        fields(item, ['id', 'role', 'why', 'handle' if from_cad else 'shape'], ['region', 'min_area_m2', 'root_radius_m', 'rebuild_width_m'])
        identity, role = item['id'], item['role']
        require(identity.strip() and len(identity.encode('utf8')) <= 120 and item['why'].strip() and role in ROLES, '对象编号、角色或理由缺失')
        require(('root_radius_m' in item) == (role == 'tree'), f'{identity} 仅树木须给根区校核半径')
        if 'rebuild_width_m' in item:
            require(from_cad and role == 'path' and len(module['items']) == 1, '单根中心线重建只能独立用于园路模块')
            entity = source_doc.entitydb.get(item['handle'])
            require(entity is not None and entity.dxf.owner == source_doc.modelspace().block_record_handle, '中心线须在模型空间')
            require(module['fit'] == 'uniform', '重建时目标基线决定弦长，须指定 uniform')
            if entity.dxftype() == 'LINE':
                ends = [entity.dxf.start, entity.dxf.end]
                bulge = 0.
            else:
                require(entity.dxftype() == 'LWPOLYLINE' and not entity.closed and len(entity) == 2
                        and not entity.has_width and tuple(entity.dxf.extrusion) == (0., 0., 1.), '中心线限直线或单弧无宽多段线')
                ends = list(entity.vertices_in_wcs())
                bulge = entity.get_points('b')[0][0]
            require(all(abs(point.z) < EPS for point in ends) and np.allclose(
                    np.array([(point.x, point.y) for point in ends])*unit, module['source_axis_m'], atol=EPS, rtol=0.), '中心线两端必须同序对准参考锚点')
            moved = band(module['target_axis_m'], item['rebuild_width_m'], -float(bulge) * target[2] / 2)
            basis = dict(handle=item['handle'], layer=entity.dxf.layer, chord_ratio=ratio, width_m=item['rebuild_width_m'])
        elif from_cad:
            entity = source_doc.entitydb.get(item['handle'])
            vertices = native(entity, unit)
            require(abs(ratio - 1) < 1e-10 or role in ('bed', 'lawn', 'water'), f'{identity} 不允许缩放实宽设施、树木或道路')
            basis = dict(handle=item['handle'], layer=entity.dxf.layer, ratio=ratio, area_before_m2=region(vertices).area)
        else:
            vertices = draw_spec(item['shape'])
            basis = dict(rebuilt=item['shape'])
        if 'region' in item:
            require(item['region'] in proof.get('regions', {}), f'{identity} 缺可核图像区域')
            basis['region'] = item['region']
        elif not from_cad:
            basis['target_only'] = True
        if 'rebuild_width_m' not in item:
            moved = transform(vertices, origin, target, ratio)
        require(role != 'tree' or len(moved) == 1, '乔木必须用冠幅圆表达')
        yield dict(id=identity, role=role, why=item['why'], module=module['name'], basis=basis,
                   vertices=moved, shape=region(moved), min_area=positive(item.get('min_area_m2', EPS)),
                   root=positive(item['root_radius_m']) if role == 'tree' else None)


def validate(items, net, checks):
    planes, trees, by_id = [], [], {}
    for part in items:
        name, patch = part['id'], part['shape']
        require(name not in by_id, f'重复对象编号 {name}')
        by_id[name] = patch
        require(patch.area >= part['min_area'], f'{name} 不满足最小面积')
        if part['root']:
            trees.append(part)
            continue
        require(net.buffer(EPS).covers(patch), f'{name} 越界或侵入扣除区，差额 {patch.difference(net).area:.6f} m²')
        for other in planes:
            overlap = other['shape'].intersection(patch).area
            require(overlap <= 1e-7, f"{name} 与 {other['id']} 面积重叠 {overlap:.6f} m²")
        planes.append(part)
    soft = unary_union([item['shape'] for item in planes if item['role'] in ('bed','lawn')])
    roots = []
    for tree in trees:
        center = Point(tree['vertices'][0, :2])
        radius = tree['root']
        require(soft.covers(center) and soft.boundary.distance(center) + EPS >= radius, f"{tree['id']} 根区不在连续种植面内")
        require(all(center.distance(point) + EPS >= radius + size for point, size in roots), f"{tree['id']} 树根区冲突")
        roots.append((center, radius))
    circulation = unary_union([part['shape'] for part in planes if part['role'] in ('path','deck','paving')])
    if not circulation.is_empty:
        require(circulation.buffer(EPS).geom_type == 'Polygon', '存在悬空硬路或平台，须补接通路或按独立场地分图')
    results = []
    require(isinstance(checks, list) and checks, '至少声明一项实尺净宽或必保面检查')
    for check in checks:
        if 'route_m' in check:
            fields(check, ['route_m', 'width_m', 'name'])
            route = LineString(coordinates(check['route_m']))
            require(route.length > EPS and route.is_simple and not route.is_ring, '通行核查中心线须连续且不自交')
            patch = route.buffer(positive(check['width_m']) / 2, cap_style='flat')
            cover = circulation
        else:
            fields(check, ['object', 'area_m', 'name'])
            patch = Polygon(coordinates(check['area_m']))
            require(check['object'] in by_id and patch.is_valid and patch.area > EPS, '必保面或目标编号无效')
            cover = by_id[check['object']]
        require(cover.buffer(EPS).covers(patch), f"{check['name']} 净宽或必保面不满足，缺 {patch.difference(cover).area:.6f} m²")
        results.append(dict(check, uncovered_m2=patch.difference(cover).area))
    return dict(checks=results, net_m2=net.area, unallocated_m2=net.difference(unary_union([item['shape'] for item in planes])).area,
                areas_m2={role: sum(item['shape'].area for item in planes if item['role'] == role) for role in ROLES if role != 'tree'},
                trees=len(trees), crown_over_net=[tree['id'] for tree in trees if not net.covers(tree['shape'])])


def emit(doc, items, unit):
    require(APP not in doc.appids, '目标已包含迁移记录，请回到未叠加的目标底图')
    doc.appids.new(APP)
    base = {entity.dxf.handle: entity.dxftype() for entity in doc.modelspace()}
    for role in {item['role'] for item in items}:
        label, color = ROLES[role]
        layer = 'LT-' + label
        require(layer not in doc.layers, f'已有同名图层 {layer}，请改用干净底图')
        doc.layers.new(layer, dxfattribs={'color': color})
    for part in items:
        points = part['vertices'].copy()
        layer = 'LT-' + ROLES[part['role']][0]
        model = doc.modelspace()
        if len(points) == 1:
            entity = model.add_circle(points[0, :2] / unit, points[0, 2] / unit, dxfattribs={'layer': layer})
        else:
            points[:, :2] /= unit
            entity = model.add_lwpolyline(points, format='xyb', close=True, dxfattribs={'layer': layer})
        entity.set_xdata(APP, [(1000, part['id']), (1000, part['role'])])
        part['output_handle'] = entity.dxf.handle
    return base


def verify_output(path, base, parts, unit, net, checks):
    doc = ezdxf.readfile(path)
    audit = doc.audit()
    require(not audit.errors and not audit.fixes and METRES.get(doc.units) == unit, 'DXF 重开审计或单位失败')
    entities = {entity.dxf.handle: entity for entity in doc.modelspace()}
    require(len(entities) == len(base) + len(parts) and all(handle in entities and entities[handle].dxftype() == kind
            for handle, kind in base.items()), '原图模型空间对象不完整')
    readback = []
    for item in parts:
        entity = entities[item['output_handle']]
        values = native(entity, unit)
        require([tag.value for tag in entity.get_xdata(APP)] == [item['id'], item['role']] and
                entity.dxf.layer == 'LT-' + ROLES[item['role']][0] and values.shape == item['vertices'].shape and
                np.allclose(values, item['vertices'], atol=1e-7, rtol=0.), f"{item['id']} 图元、弧或来源回读不一致")
        readback.append(dict(item, vertices=values, shape=region(values)))
    return validate(readback, net, checks)


def transfer(brief, output, report):
    brief, output, report = [Path(value).resolve() for value in (brief, output, report)]
    cfg = json.loads(brief.read_text('utf-8-sig'))
    fields(cfg, ['target', 'reference', 'modules', 'checks', 'pending'])
    site, source = cfg['target'], cfg['reference']
    fields(site, ['path', 'boundary', 'exclude', 'basis', 'sha256'], ['unit_code', 'unit_basis'])
    mode = source.get('mode')
    require(mode in ('cad','image'), '参考类型应为 cad 或 image')
    if mode == 'image':
        fields(source, ['mode', 'path', 'view', 'regions', 'sha256'])
    else:
        fields(source, ['mode', 'path', 'sha256'], ['unit_code', 'unit_basis'])
    require(isinstance(site['exclude'], list) and site['basis'].strip() and isinstance(cfg['pending'], list), '须说明底图依据、扣除面和待核项')
    target_path, source_path = [(brief.parent / spec['path']).resolve() for spec in [site,source]]
    require(output.suffix.lower() == '.dxf' and report.suffix.lower() == '.json' and
            len({brief, output, report, target_path, source_path}) == 5 and not output.exists() and not report.exists(),
            '请指定独立且未占用的 DXF、JSON 新文件，禁止覆盖输入或旧成果')
    hashes = [digest(path) for path in (target_path, source_path)]
    require(hashes[1] == source['sha256'] and hashes[0] == site['sha256'], '参考或目标版本已变，请重新核读')
    doc, unit = read_plan(target_path, site)
    if not doc.units:
        doc.units = site['unit_code']
    handles = [site['boundary'], *site['exclude']]
    require(len(set(handles)) == len(handles), '边界与扣除面不能重复')
    boundary, *exclusions = frame_regions(doc, handles, scale=unit)
    require(all(boundary.intersection(mask).area > EPS for mask in exclusions), '存在场外扣除面，请核对坐标或句柄')
    net = boundary.difference(unary_union(exclusions))
    require(net.is_valid and net.area > EPS, '扣除后无有效设计场地')
    source_doc, source_unit, proof = None, None, {}
    if mode == 'cad':
        source_doc, source_unit = read_plan(source_path, source)
    else:
        proof = image_evidence(source_path, source)
    parts = [part for module in cfg['modules'] for part in place(module, source_doc, source_unit, proof)]
    require(len(set(module['name'] for module in cfg['modules'])) == len(cfg['modules']), '模块名称重复')
    if mode == 'cad':
        require(any('handle' in part['basis'] for part in parts), '未实际迁移 CAD 参考对象')
    else:
        require({part['basis']['region'] for part in parts if 'region' in part['basis']} == set(proof['regions']), '图像依据须逐项落地')
    validate(parts, net, cfg['checks'])
    base = emit(doc, parts, unit)
    output.parent.mkdir(parents=True, exist_ok=True)
    report.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        temporary = Path(work) / 'plan.dxf'
        doc.saveas(temporary)
        audit = verify_output(temporary, base, parts, unit, net, cfg['checks'])
        info = dict(status='verified_concept', mode=mode, unit_m=unit, source_unit_m=source_unit, reference=proof,
                    target_sha256=hashes[0], source_sha256=hashes[1], brief_sha256=digest(brief), dxf_sha256=digest(temporary),
                    target=site, original_objects=len(base), audit=audit, pending=cfg['pending'],
                    limits='只校核已登记的二维对象、净宽和必保面；未分配面积不等于草坪。非合规或施工审查。',
                    items=[dict({key:value for key,value in item.items() if key not in ('shape','vertices')},
                                area_m2=item['shape'].area, vertices_m=item['vertices'].tolist()) for item in parts])
        payload = json.dumps(info, ensure_ascii=False, allow_nan=False, indent=2)
        require(hashes == [digest(path) for path in (target_path, source_path)], '处理中源文件已变化')
        with report.open('x', encoding='utf8') as stream:
            stream.write(payload)
        created = False
        try:
            with temporary.open('rb') as source_stream, output.open('xb') as dest:
                created = True
                shutil.copyfileobj(source_stream, dest)
            require(digest(output) == info['dxf_sha256'], '落盘文件校验不符')
        except (OSError, ValueError):
            if created:
                output.unlink()
            report.unlink()
            raise
    return dict(status=info['status'], mode=mode, objects=len(parts), dxf=str(output), report=str(report), pending=cfg['pending'])

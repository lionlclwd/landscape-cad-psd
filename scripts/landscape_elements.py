"""Shared plan evidence for stone strips, seating, overhead structures and pedestrian crossings."""
import re
from collections import defaultdict
from functools import lru_cache

STRIP = r'条石|石条(?!纹|形)|\b(?:stone[ -]?(?:strip|bar)s?|strip[ -]?stones?)\b'
SEAT = r'[坐座][椅凳]|长凳|石[椅凳]|条凳|\b(?:bench(?:es)?|seating)\b'
BENCH = rf'(?:{STRIP}).*?(?:{SEAT}|坐面)|(?:{SEAT}).*?(?:{STRIP})|(?:条石|石条)[椅凳]|石[材质]条凳|条形(?:花岗[岩石]|石材|石质|青石)[坐座]?[椅凳]|\bstone[ -]?(?:block[ -]?)?bench(?:es)?\b'
PERGOLA = r'廊架|景观连廊|花架|藤架|\bpergolas?\b|shade[ -]+trellis'
STEPS = r'台阶|阶梯|梯步|梯级|石阶|踏步(?!石)|\b(?:steps?|stairs?|stairway|staircase)\b'
STEPPERS = r'汀步|汀石|飞石|跳石|步石|踏石|\bstepping[ -]?stones?\b'
GROUND_ELEMENTS = {
    'strip_stone': ('景观条石', STRIP, 'BABAB0'),
    'landscape_steps': ('景观台阶', STEPS, 'CBCAC2'),
    'stepping_stone': ('汀步', STEPPERS, 'D3D2C7'),
}
ELEMENTS = {**GROUND_ELEMENTS, 'stone_bench': ('条石座椅', BENCH, 'D4CFC2'),
            'pergola': ('景观廊架', PERGOLA, 'BFAB8F')}
GROUND_OBSTACLES = (*GROUND_ELEMENTS, 'stone_bench')
COMPONENT = re.compile(r'标注|尺寸|引线|编号|标高|索引|轴线|中心线|定位线|控制线|范围|分缝|伸缩缝|防滑条|'
                       r'柱|基础|梁|檩条|扶手|栏杆|栏板|灯|排水|阴影|投影|靠背|支脚|树池边|箭头|侧带|坡向|上行符号|下行符号|'
                       r'(?:台阶|汀步|廊架|座椅|条石)(?:两侧|周边|外围|旁|边缘|侧面|前后|下方)|'
                       r'\b(?:post|column|beam|footing|railing|shadow|dimension|label|note|arrow|light)s?\b', re.I)
CONTEXT = re.compile(r'图例|图签|图框|大样|剖面|立面|详图|示意图|效果图|材料表|统计表|说明|拆除|取消|'
                     r'仿汀步|模拟|意向|拟建方案|\b(?:legend|section|detail|elevation|demolition)\b', re.I)
OTHER_USE = re.compile(r'墙|压顶|饰面|贴面|干挂|\b(?:wall|coping|cladding)\b', re.I)
PAVING = re.compile(r'铺装|铺地|铺砌|步道|园路|石板路|条石路|\bpav(?:ing|ement|ers?)\b', re.I)
GENERIC_OUTLINE = re.compile(r'^(?:yyy)?(?:景观|小品|构筑物|设施|硬景|石材|坐凳|座椅|石凳|条石|景观条石)(?:外?轮廓|平面)?$', re.I)


@lru_cache(maxsize=4096)
def element_hint(name):
    """Return one functional role, or an explicit reason not to infer it."""
    name = name.replace('_', ' ').strip()
    has_strip = re.search(STRIP, name, re.I)
    seat = re.search(SEAT, name, re.I)
    bench = re.search(BENCH, name, re.I)
    pergola = re.search(PERGOLA, name, re.I)
    stairs = re.search(STEPS, name, re.I)
    crossing = re.search(STEPPERS, name, re.I)
    if not (has_strip or seat or bench or pergola or stairs or crossing):
        return None
    if CONTEXT.search(name) or COMPONENT.search(name):
        return 'review', 'not_plan_outline'
    if sum(bool(match) for match in (bench or seat, pergola, stairs, crossing)) > 1:
        return 'review', 'conflicting_functions'
    if re.search(r'及|与|、|或|\+|汀步式|条石式|台阶式|等景观|地形线|护岸|砌体|防护网', name):
        return 'review', 'mixed_context'
    if re.search(r'路缘|路沿|侧石|平石|收边|镶边|缘石|\b(?:kerb|curb)\b', name, re.I):
        return 'review', 'other_use'
    if OTHER_USE.search(name):
        return ('review', 'other_use') if bench or seat or pergola or stairs or crossing else None
    if re.search(r'坡道|楼梯间|室内|建筑台阶|栈道|等高线|草坡|仿石|仿花岗|\b(?:ramp|indoor|imitation)\b', name, re.I):
        return 'review', 'mixed_context'
    if pergola and re.search(r'廊架下|绿地|绿化|草地|草坪|水池|地被|地坪|种植', name):
        return 'review', 'mixed_context'
    if (bench or pergola or seat) and PAVING.search(name):
        return 'review', 'conflicting_functions'
    if bench and re.search(r'木[质制]?[坐座][椅凳]|木条凳|木坐面|塑木|不锈钢座椅|\bwood(?:en)? bench\b', name, re.I):
        return 'review', 'conflicting_materials'
    if bench:
        return 'stone_bench', None
    if seat:
        return 'review', 'seat_without_strip_evidence'
    if pergola:
        return 'pergola', None
    if crossing:
        if re.search(r'铺砖|排版|汀步路|汀步步道|汀步道|铺装分格|铺装带|铺装面', name):
            return 'review', 'continuous_paving'
        if '踏步石' in name and not re.search(r'汀步|跳石|飞石', name):
            return 'review', 'ambiguous_tread'
        return 'stepping_stone', None
    if stairs:
        if stairs[0].lower().startswith('stair') and not re.search(r'景观|室外|园路|庭院|landscape|garden|outdoor|exterior', name, re.I):
            return None
        if stairs[0] == '踏步' and not re.search(r'台阶|梯段|楼梯|级踏步|阶梯|梯级|石阶', name):
            return 'review', 'ambiguous_tread'
        return 'landscape_steps', None
    if PAVING.search(name):
        return None
    return 'strip_stone', None


def edge_chains(entities):
    """Yield only unbranched closed cycles. Directions may differ in the source CAD."""
    from ezdxf import path as cadpath

    joints = defaultdict(list)
    edges = {}
    for entity in entities:
        path = cadpath.make_path(entity)
        start, end = (tuple(round(value, 6) for value in point) for point in (path.start, path.end))
        if len(path) and start != end:
            handle = entity.dxf.handle
            edges[handle] = start, end
            joints[start].append(handle)
            joints[end].append(handle)
    remaining = set(edges)
    for handle, (start, end) in edges.items():
        if handle not in remaining:
            continue
        chain = [(handle, False)]
        remaining.remove(handle)
        while end != start and len(joints[end]) == 2:
            choices = [other for other in joints[end] if other in remaining]
            if len(choices) != 1:
                break
            other = choices[0]
            remaining.remove(other)
            first, last = edges[other]
            chain.append((other, end == last))
            end = first if end == last else last
        if end == start and len(joints[start]) == 2:
            yield chain


def edge_ring(entities, matrix):
    from ezdxf import path as cadpath

    chains = list(edge_chains(entities))
    if len(chains) != 1 or len(chains[0]) != len(entities):
        raise ValueError('Expected one continuous, unbranched CAD outline')
    by_handle = {entity.dxf.handle: entity for entity in entities}
    points = []
    for handle, reverse in chains[0]:
        path = cadpath.make_path(by_handle[handle]).transform(matrix)
        part = list(path.flattening(.01, segments=8))
        if reverse:
            part.reverse()
        points.extend(part[:-1])
    return points


def topology_checks(items):
    """Compare actual footprints, not bounding boxes, in the same drawing coordinates."""
    from shapely import STRtree

    shapes = [item['shape'] for item in items]
    spatial = STRtree(shapes)
    issues = {}
    for index, item in enumerate(items):
        shape = item['shape']
        role = item['role']
        if role in ('strip_stone', 'stone_bench'):
            rectangle = shape.minimum_rotated_rectangle
            corners = list(rectangle.exterior.coords)
            lengths = [sum((first - last)**2 for first, last in zip(start, end))
                       for start, end in zip(corners, corners[1:])]
            if max(lengths) < 1.5**2 * min(lengths):
                issues[index] = 'not_elongated'
        for neighbor in spatial.query(shape, predicate='intersects'):
            if neighbor >= index:
                continue
            other = shapes[neighbor]
            other_role = items[neighbor]['role']
            if shape.equals(other):
                if role == other_role:
                    issues.setdefault(index, 'duplicate_outline')
                    continue
                reason = 'conflicting_functions'
            elif role == other_role == 'stepping_stone':
                reason = 'no_open_gap'
            elif (role == 'pergola') != (other_role == 'pergola') or shape.touches(other):
                continue
            else:
                reason = 'overlapping_outlines'
            issues[index] = issues[neighbor] = reason
    return issues

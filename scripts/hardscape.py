"""Resolve visible CAD occurrences for editable landscape details and plan surfaces."""
import math
import re
from collections import Counter, defaultdict
from functools import lru_cache

from ezdxf import path as cadpath
from ezdxf.math import Matrix44
from shapely.geometry import LineString, Point, Polygon
from shapely.strtree import STRtree

from landscape_elements import (COMPONENT, CONTEXT, ELEMENTS, GENERIC_OUTLINE, GROUND_ELEMENTS,
                                edge_chains, edge_ring, element_hint, topology_checks)


TITLE = re.compile(r"图框|图签|标题栏|图例|索引表|材料表|title[\s_-]*block|legend", re.I)
WALL = re.compile(r"挡(?:土)?墙|景墙|景观墙|形象墙|标[识志]墙|logo[\s_-]*墙|条石墙|\bwall\b", re.I)
RETAIN = re.compile(r"挡(?:土)?墙|护坡墙|retaining[\s_-]*wall", re.I)
SIGN = re.compile(r"logo|标[识志](?:墙|牌|图形)|形象墙|signage|sign[\s_-]*wall", re.I)
STONE = re.compile(r"石材|花岗[岩石]|大理石|青石|砂岩|板岩|碎拼石|卵石|块石|石板|条石|石条|仿石|granite|marble|flagstone|\bstone\b", re.I)
COPING = re.compile(r"压顶|墙顶|coping|capstone", re.I)
FACING = re.compile(r"饰面|挂[贴]石|干挂|贴面|cladding|veneer|facing", re.I)
PAVE = re.compile(r"铺[装地砌]|地铺|石板路|条石(?:路(?!缘|沿)|步道|园路)|pav(?:e[d]?|ing|er[s]?)", re.I)
ROCK = re.compile(r"置石|景石|孤石|boulder|specimen[\s_-]*rock", re.I)
PHASE = re.compile(r"拆除|已拆|取消|示意图例|demoli|remove", re.I)
FACILITIES = {
    "management_building": ("管理用房", r"管理用房|管理房|管理服务用房|园务用房|物业用房|park\s+(?:office|administration)|management\s+(?:office|building)", "BBBAB0", 3.6),
    "restroom": ("公厕", r"公共卫生间|公共厕所|公厕|厕所|卫生间|洗手间|\b(?:wc|toilets?|restrooms?)\b", "B0BCBF", 3.0),
    "stone_bench": (*ELEMENTS['stone_bench'], .45),
    "pergola": (*ELEMENTS['pergola'], 2.8),
    "sculpture": ("雕塑小品", r"雕塑|景观小品|艺术装置|景观装置|\bsculptures?\b|public\s+art", "A29E94", 1.6),
}
NON_PLAN = re.compile(r"立面|剖面|详图|轴测|索引|大样|设备表|指示牌|标识牌|洁具|厕位|蹲位|"
                      r"\b(?:elevation|section|detail|schedule|sign)\b", re.I)
FACILITY_COMPONENT = re.compile(r"栏杆|扶手|灯具|玻璃|门窗|铺装|投影|阴影|\b(?:shadow|paving)\b", re.I)
OUTLINE = re.compile(r"屋面轮廓|屋顶轮廓|屋盖轮廓|主体轮廓|外轮廓|平面轮廓|\b(?:roof|footprint|outline)\b", re.I)
BUILDING_LAYER = re.compile(r"建筑|屋顶|屋面|房屋|\b(?:building|roof|arch)\b", re.I)


def _is_closed(entity):
    typ = entity.dxftype()
    return typ in ("HATCH", "CIRCLE") or (typ in ("LWPOLYLINE", "POLYLINE") and entity.is_closed)


def _element_closed(entity):
    if entity.dxftype() == 'ELLIPSE':
        return math.isclose(entity.dxf.end_param - entity.dxf.start_param, math.tau, abs_tol=1e-8)
    if entity.dxftype() == 'SPLINE':
        return entity.closed and cadpath.make_path(entity).is_closed
    return _is_closed(entity)


@lru_cache(maxsize=4096)
def detail_role(name):
    name = name.replace("_", " ").strip()
    if TITLE.search(name) or PHASE.search(name):
        return None
    roles = [key for key, (_, pattern, _, _) in FACILITIES.items() if re.search(pattern, name, re.I)]
    hint = element_hint(name)
    if hint:
        role, reason = hint
        if NON_PLAN.search(name) or reason == 'not_plan_outline' or (role == 'pergola' and FACILITY_COMPONENT.search(name)):
            return None
        if any(other not in ELEMENTS and re.search(FACILITIES[other][1], name.replace('景观小品', ''), re.I)
               for other in roles):
            role, reason = 'review', 'conflicting_functions'
        finish = 'stone' if role in ('strip_stone', 'stone_bench') or STONE.search(name) else None
        record = dict(role=role, signage=False, retaining=False, finish=finish)
        if reason:
            record['review_reason'] = reason
        return record
    if roles:
        if NON_PLAN.search(name) or FACILITY_COMPONENT.search(name):
            return None
        # A room named inside a separately named building does not turn its whole roof into a restroom.
        if len(roles) > 1:
            return dict(role="review", signage=False, retaining=False, finish=None)
        return dict(role=roles[0], signage=False, retaining=False, finish=None)
    retaining = bool(RETAIN.search(name))
    wall = bool(WALL.search(name) or retaining)
    sign = bool(SIGN.search(name))
    stone = bool(STONE.search(name))
    paving = bool(PAVE.search(name))
    rock = bool(ROCK.search(name))
    cap = bool(COPING.search(name))
    face = bool(FACING.search(name))
    if not (wall or sign or stone or cap or rock or face):
        return None
    # "仿石" describes the appearance. It is insufficient to specify natural stone.
    imitation = bool(re.search(r"仿石|仿花岗|仿大理石|stone[\s-]*effect", name, re.I))
    concrete = bool(re.search(r"混凝土|清水砼|concrete", name, re.I))
    alternatives = bool(re.search(r"(?:石材|花岗岩|stone)\s*(?:或|/|or)\s*(?:混凝土|砼|concrete)|"
                                  r"(?:混凝土|砼|concrete)\s*(?:或|/|or)\s*(?:石材|花岗岩|stone)", name, re.I))
    role = "material_only"
    if alternatives or (wall and paving) or (rock and (wall or paving)) or (cap and face):
        role = "review"
    elif cap:
        role = "wall_top"
    elif face:
        role = "wall_face"
    elif wall:
        role = "wall"
    elif rock:
        role = "landscape_rock"
    elif paving and (stone or imitation):
        role = "imitation_paving" if imitation else "stone_paving"
    elif sign:
        role = "sign_graphic"
    finish = "stone_effect" if imitation else "stone" if stone else "concrete" if concrete else None
    return dict(role=role, signage=sign, retaining=retaining, finish=None if alternatives else finish)


def _name(entity):
    layer = entity.dxf.layer
    if entity.dxftype() == "INSERT":
        return layer + " " + entity.dxf.name
    return layer


def _visible(doc, entity):
    layer = doc.layers.get(entity.dxf.layer) if entity.dxf.layer in doc.layers else None
    return not entity.dxf.get("invisible", 0) and not (layer and (layer.is_off() or layer.is_frozen()))


def _sheet_block(block):
    return TITLE.search(block.name) or any(TITLE.search(e.dxf.layer) for e in block if e.dxftype() in ("TEXT", "MTEXT", "ATTDEF"))


def placed_details(doc):
    """Discover named occurrences from model space. Annotation text alone is not a footprint."""
    cache = {}
    def scan(layout, ancestors):
        found = []
        for entity in layout:
            typ = entity.dxftype()
            if typ not in ("INSERT", "LWPOLYLINE", "POLYLINE", "CIRCLE", "HATCH", "LINE", "ARC", "ELLIPSE", "SPLINE"):
                continue
            name = _name(entity)
            if TITLE.search(name) or PHASE.search(name) or not _visible(doc, entity):
                continue
            block = None
            if typ == "INSERT":
                block = doc.blocks.get(entity.dxf.name)
                if block is None or block.name in ancestors:
                    continue
                if block.name not in cache:
                    cache[block.name] = None if _sheet_block(block) else scan(block, ancestors | {block.name})
                if cache[block.name] is None:
                    continue
            role = detail_role(name)
            if role:
                found.append(dict(path=[entity.dxf.handle], source_name=name.strip(), entity_type=typ, **role))
            if block is not None:
                for child in cache[block.name]:
                    found.append(dict(child, path=[entity.dxf.handle, *child["path"]]))
        return found
    return scan(doc.modelspace(), set())


def footprint(doc, rule):
    """Resolve a reviewed handle path in its placed instance, with optional linked short label."""
    handles = rule["path"]
    layout = doc.modelspace()
    matrix = Matrix44()
    evidence = []
    if not handles:
        raise ValueError("Missing hardscape occurrence")
    for i, handle in enumerate(handles):
        entity = doc.entitydb[handle]
        if entity.dxf.owner != layout.block_record_handle or not _visible(doc, entity):
            raise ValueError("Hardscape handle outside its visible occurrence: " + handle)
        name = _name(entity)
        if TITLE.search(name) or PHASE.search(name) or (rule["role"] in (*FACILITIES, *GROUND_ELEMENTS) and NON_PLAN.search(name)):
            raise ValueError("Sheet or removed detail: " + handle)
        evidence.append(name)
        if i < len(handles) - 1:
            if entity.dxftype() != "INSERT" or entity.mcount != 1:
                raise ValueError("Expected one placed INSERT: " + handle)
            layout = doc.blocks[entity.dxf.name]
            if _sheet_block(layout):
                raise ValueError("Title block or legend in hardscape path: " + handle)
            matrix = entity.matrix44() @ matrix
    if rule.get("label_handle"):
        label = doc.entitydb[rule["label_handle"]]
        if label.dxf.owner != layout.block_record_handle or label.dxftype() not in ("TEXT", "MTEXT") or not _visible(doc, label):
            raise ValueError("Invalid linked hardscape label")
        text = label.plain_text().strip()
        if text != rule["label"] or TITLE.search(text) or PHASE.search(text):
            raise ValueError("Changed hardscape label: " + text)
        if rule['role'] in ELEMENTS and _linked_role(entity, label) != rule['role']:
            raise ValueError('Expected a short plan label: ' + label.dxf.handle)
        evidence.append(text)
    role = detail_role(" ".join(evidence))
    leaf = detail_role(evidence[-1])
    if (role and leaf and leaf['role'] not in ('review', 'material_only') and role['role'] not in ELEMENTS
            and not role.get('review_reason')):
        role = dict(role, role=leaf['role'])
    if not role or role["role"] != rule["role"] or role["role"] in ("material_only", "review", "wall_face"):
        raise ValueError("Hardscape plan role requires matching object evidence: " + "/".join(handles))
    typ = entity.dxftype()
    if 'edge_handles' in rule:
        members = rule['edge_handles']
        if rule['role'] not in ELEMENTS or not members or members[0] != handles[-1]:
            raise ValueError('Inconsistent plan edge handles')
        edges = [doc.entitydb.get(handle) for handle in members]
        if any(edge is None or edge.dxf.owner != entity.dxf.owner or edge.dxf.layer != entity.dxf.layer
               or not _open_edge(edge) or not _visible(doc, edge) for edge in edges):
            raise ValueError('Changed plan edge source: ' + handles[-1])
        return dict(role, source_name=' / '.join(evidence)), [edge_ring(edges, matrix)]
    if typ == "HATCH":
        paths = [cadpath.from_hatch_boundary_path(p, entity.ocs(), elevation=entity.dxf.elevation.z)
                 for p in entity.paths.rendering_paths(entity.dxf.hatch_style)]
    elif _is_closed(entity) or (rule['role'] in ELEMENTS and _element_closed(entity)):
        paths = [cadpath.make_path(entity)]
    else:
        raise ValueError("Hardscape footprint needs closed CAD geometry: " + handles[-1])
    rings = [list(part.transform(matrix).flattening(.01, segments=8)) for path in paths
             for part in (path.sub_paths() if path.has_sub_paths else [path])]
    if rule.get('label_basis') == 'inside':
        shape = _element_shape(rings)
        if not rule.get('label_handle') or shape is None or not shape.contains(_label_point(label)):
            raise ValueError('Plan label is no longer inside its footprint')
    return dict(role, source_name=" / ".join(evidence)), rings


def _labeled_buildings(doc, occupied, project, building_outlines):
    """Pair a short management/WC label with one containing building footprint."""
    if not building_outlines:
        return
    shapes = [shape for _, shape in building_outlines]
    spatial = STRtree(shapes)
    labels = {}
    for entity in doc.modelspace().query("TEXT MTEXT"):
        if not _visible(doc, entity) or TITLE.search(entity.dxf.layer) or NON_PLAN.search(entity.dxf.layer):
            continue
        text = entity.plain_text().strip()
        if len(text) > 24 or re.search(r"[\n，。；：;,]", text):
            continue
        role = (detail_role(text) or {}).get("role")
        if role not in ("management_building", "restroom"):
            continue
        point = entity.get_placement()[1] if entity.dxftype() == "TEXT" else entity.dxf.insert
        hits = spatial.query(Point(project(point)), predicate="within")
        if len(hits) == 1:
            index = int(hits[0])
            labels.setdefault(index, []).append((role, entity.dxf.handle, text))
    for index, matches in labels.items():
        roles = {match[0] for match in matches}
        handle, _ = building_outlines[index]
        if len(roles) == 1 and (handle,) not in occupied:
            role, label_handle, text = matches[0]
            yield role, [handle], dict(label_handle=label_handle, label=text)


def _open_edge(entity):
    return entity.dxftype() in ('LINE', 'ARC', 'LWPOLYLINE', 'POLYLINE', 'ELLIPSE', 'SPLINE') and not _element_closed(entity)


def _label_point(label):
    point = label.get_placement()[1] if label.dxftype() == 'TEXT' else label.dxf.insert
    return Point(point.x, point.y)


def _element_label(label):
    text = label.plain_text().strip()
    layer = label.dxf.layer
    if (len(text) > 24 or re.search(r'[\r\n；。，：,;:]|建议|拟设|宜设|非|取消|详见|应|不得|改为', text)
            or TITLE.search(layer) or NON_PLAN.search(layer) or PHASE.search(layer) or CONTEXT.search(layer)):
        return None
    semantic = detail_role(text) or {}
    role = semantic.get('role')
    if role in ELEMENTS:
        return role
    if semantic.get('review_reason') or role in ('wall', 'wall_top', 'wall_face', 'stone_paving', 'landscape_rock'):
        return 'review'
    return None


def _linked_role(entity, label):
    role = _element_label(label)
    layer = entity.dxf.layer
    text = label.plain_text().strip()
    seat_pattern = r'(?:yyy)?(?:休闲|景观|石质|石材)?(?:[坐座][椅凳]|石凳|石椅)'
    if ((role == 'strip_stone' and re.fullmatch(seat_pattern, layer, re.I)) or
            ((detail_role(layer) or {}).get('role') in ('strip_stone', 'stone_bench') and
             re.fullmatch(seat_pattern, text, re.I))):
        return 'stone_bench'
    return role


def _element_labels(doc):
    labels = []
    for label in doc.modelspace().query('TEXT MTEXT'):
        if _visible(doc, label) and (role := _element_label(label)):
            labels.append((_label_point(label), role, label))
    if not labels:
        return {}
    indices = STRtree([row[0] for row in labels])
    hits = defaultdict(list)
    for entity in doc.modelspace().query('LWPOLYLINE POLYLINE CIRCLE HATCH ELLIPSE SPLINE'):
        layer = entity.dxf.layer
        if not (layer == '0' or GENERIC_OUTLINE.fullmatch(layer) or (detail_role(layer) or {}).get('role') in ELEMENTS):
            continue
        if not (_visible(doc, entity) and _element_closed(entity)):
            continue
        paths = cadpath.from_hatch(entity) if entity.dxftype() == 'HATCH' else [cadpath.make_path(entity)]
        shape = _element_shape([list(path.flattening(.01, segments=8)) for path in paths])
        if shape is not None:
            for index in indices.query(shape, predicate='contains'):
                hits[index].append(entity.dxf.handle)
    linked = defaultdict(list)
    for index, handles in hits.items():
        _, role, label = labels[index]
        named = [handle for handle in handles if doc.entitydb[handle].dxf.layer != '0']
        choices = named or handles
        for handle in choices:
            entity = doc.entitydb[handle]
            if role != 'review' or (detail_role(entity.dxf.layer) or {}).get('role') in ELEMENTS:
                linked[handle].append((_linked_role(entity, label) if len(choices) == 1 else None, label))
    return linked


def _element_shape(rings):
    result = Polygon()
    for ring in rings:
        if len(ring) < 3:
            return None
        polygon = Polygon([(point.x, point.y) for point in ring])
        if not polygon.is_valid or polygon.area <= 0:
            return None
        left, bottom, right, top = polygon.bounds
        if max(point.z for point in ring) - min(point.z for point in ring) > max(1e-6, 1e-4 * max(right-left, top-bottom)):
            return None
        if not result.is_empty and result.boundary.intersects(polygon.boundary):
            return None
        result = result.symmetric_difference(polygon)
    return result if not result.is_empty and result.is_valid else None


def _element_children(doc, insert, role):
    block = doc.blocks[insert.dxf.name]
    closed = [child for child in block if _visible(doc, child) and _element_closed(child)
              and not (NON_PLAN.search(child.dxf.layer) or COMPONENT.search(child.dxf.layer)
                       or CONTEXT.search(child.dxf.layer) or FACILITY_COMPONENT.search(child.dxf.layer))]
    outlines = [child for child in closed if OUTLINE.search(child.dxf.layer)]
    choices = outlines or [child for child in closed if child.dxf.layer == '0']
    if (role in ('landscape_steps', 'stepping_stone') or
            (role == 'pergola' and re.search(r'顶格栅|格栅顶|roof slats', insert.dxf.name, re.I))) and not outlines:
        return choices
    if len(choices) == 1 and not (role == 'pergola' and not outlines and choices[0].dxftype() == 'CIRCLE'):
        return choices
    return []


def _stair_index(doc, parents, entities):
    matrix = Matrix44()
    for handle in parents:
        matrix = doc.entitydb[handle].matrix44() @ matrix
    if parents:
        block = doc.blocks[doc.entitydb[parents[-1]].dxf.name]
        entities = [*entities, *(child for child in block if child.dxf.layer == '0' and _open_edge(child)
                                 and _visible(doc, child))]
    lines, handles = [], []
    for entity in entities:
        points = cadpath.make_path(entity).transform(matrix).flattening(.01, segments=8)
        coords = [(point.x, point.y) for point in points]
        if len(coords) > 1:
            lines.append(LineString(coords))
            handles.append(entity.dxf.handle)
    return STRtree(lines), handles


def _tread_lines(shape, spatial, handles):
    matches = {}
    tolerance = max(shape.length * 1e-7, 1e-7)
    for index in sorted(spatial.query(shape.buffer(tolerance), predicate='covers')):
        line = spatial.geometries[index]
        if (line.is_simple and line.length > 0 and
                all(shape.boundary.distance(Point(line.coords[end])) <= tolerance for end in (0, -1)) and
                shape.contains(line.interpolate(.5, normalized=True))):
            matches[handles[index]] = line
    if len(matches) < 2:
        return {}
    lines = list(matches.values())
    index = STRtree(lines)
    if any(len(index.query(line, predicate='intersects')) > 1 for line in lines):
        return {}
    return {handle: list(line.coords) for handle, line in matches.items()}


def plan_elements(doc, records, frames=(), reviewed_paths=()):
    """Resolve the same placed geometry for CAD preflight and editable board layers."""
    reviews, candidates = [], []
    edges = defaultdict(list)
    linked = _element_labels(doc)
    rules = {}

    def review(path, reason, role=None):
        reviews.append(dict(path=list(path), role=role, reason=reason))

    def add(path, role, **evidence):
        name, _, color = ELEMENTS[role]
        rules[tuple(path)] = dict(path=list(path), role=role, name=name, color=color, **evidence)

    for record in records:
        role, path = record['role'], record['path']
        if role not in ELEMENTS and not record.get('review_reason'):
            continue
        if len(path) == 1 and path[0] in linked:
            continue
        entity = doc.entitydb[path[-1]]
        if role == 'review':
            review(path, record['review_reason'])
        elif any(doc.entitydb[handle].mcount != 1 for handle in path[:-1]):
            review(path, 'array_occurrence', role)
        elif entity.dxftype() == 'INSERT':
            if entity.mcount != 1:
                review(path, 'array_occurrence', role)
                continue
            children = _element_children(doc, entity, role)
            if not children and not any((detail_role(_name(child)) or {}).get('role') == role
                                        for child in doc.blocks[entity.dxf.name] if _visible(doc, child)):
                review(path, 'no_unique_outline', role)
            for child in children:
                add([*path, child.dxf.handle], role)
        elif _element_closed(entity):
            add(path, role)
        elif _open_edge(entity):
            edges[tuple(path[:-1]), entity.dxf.layer, role].append(entity)
    stair_edges = defaultdict(list)
    for (parents, layer, role), entities in edges.items():
        unused = {entity.dxf.handle for entity in entities}
        for chain in edge_chains(entities):
            handles = [handle for handle, _ in chain]
            unused.difference_update(handles)
            add([*parents, handles[0]], role, edge_handles=handles)
        if unused and role == 'landscape_steps':
            stair_edges[parents].extend(doc.entitydb[handle] for handle in sorted(unused))
        elif unused:
            review([*parents, min(unused)], 'open_or_branched_edges', role)
            reviews[-1]['edge_handles'] = sorted(unused)
    for handle, matches in linked.items():
        roles = {role for role, _ in matches}
        if 'review' in roles or None in roles or len(roles) != 1:
            review([handle], 'ambiguous_label')
            reviews[-1]['label_handles'] = [label.dxf.handle for _, label in matches]
            continue
        role, label = matches[0]
        if doc.entitydb[handle].dxf.layer == '0':
            review([handle], 'anonymous_outline', role)
            reviews[-1]['label_handles'] = [label.dxf.handle]
            continue
        add([handle], role, label_handle=label.dxf.handle, label=label.plain_text().strip(), label_basis='inside')
    for path, rule in rules.items():
        if path in reviewed_paths:
            continue
        try:
            semantic, rings = footprint(doc, rule)
        except ValueError:
            review(path, 'conflicting_or_invalid_evidence', rule['role'])
            continue
        shape = _element_shape(rings)
        if shape is None:
            review(path, 'invalid_plan_geometry', rule['role'])
            continue
        if frames and not any(frame.covers(shape) for frame in frames):
            review(path, 'outside_frame', rule['role'])
            continue
        candidates.append(dict(rule=rule, role=rule['role'], semantic=semantic, rings=rings, shape=shape))
    issues = topology_checks(candidates)
    accepted = []
    used_edges = set()
    stair_indices = {}
    for index, item in enumerate(candidates):
        if index in issues:
            review(item['rule']['path'], issues[index], item['role'])
        else:
            path = item['rule']['path']
            if item['role'] == 'landscape_steps':
                parents = tuple(path[:-1])
                if parents not in stair_indices:
                    stair_indices[parents] = _stair_index(doc, parents, stair_edges.get(parents, ()))
                if stair_indices[parents][1] and (lines := _tread_lines(item['shape'], *stair_indices[parents])):
                    item['semantic']['tread_lines'] = lines
                    used_edges.update((*parents, handle) for handle in lines)
            accepted.append(item)
    for parents, entities in stair_edges.items():
        unused = [entity.dxf.handle for entity in entities if (*parents, entity.dxf.handle) not in used_edges]
        if unused:
            review([*parents, unused[0]], 'open_or_branched_edges', 'landscape_steps')
            reviews[-1]['edge_handles'] = unused
    return accepted, reviews


def element_report(doc, records, frames, invalid_mapping=False):
    items, reviews = ([], []) if invalid_mapping else plan_elements(doc, records, frames)
    rows = [dict(**item['rule'], source_name=item['semantic']['source_name'],
                 tread_handles=list(item['semantic'].get('tread_lines', {})),
                 basis='linked_label' if 'label_handle' in item['rule'] else
                       'joined_edges' if 'edge_handles' in item['rule'] else 'named_outline',
                 bounds_cad=list(item['shape'].bounds)) for item in items]
    counts = Counter(row['role'] for row in rows)
    return dict(scan_status='invalid_mapping' if invalid_mapping else 'evaluated',
                footprint_count=len(rows), by_role={role: counts[role] for role in ELEMENTS},
                items=rows, review_count=len(reviews), review=reviews)


def automatic_footprints(doc, site, project, reviewed_paths):
    from shapely.ops import unary_union

    names = {'wall':'墙体', 'wall_top':'压顶', 'stone_paving':'石材铺装',
             'landscape_rock':'置石', 'sign_graphic':'标识图形'}
    colors = {'wall':'A9ACA7', 'wall_top':'D2D2CB', 'stone_paving':'C1C3BD',
              'landscape_rock':'92958B', 'sign_graphic':'515956'}
    for role, (name, _, color, _) in FACILITIES.items():
        names[role], colors[role] = name, color
    candidates = []
    records = placed_details(doc)
    for record in records:
        role = record['role']
        if role not in names or role in ELEMENTS:
            continue
        handles = record['path']
        entity = doc.entitydb[handles[-1]]
        if entity.dxftype() == 'INSERT':
            block = doc.blocks[entity.dxf.name]
            if role in FACILITIES:
                closed = [child for child in block if _is_closed(child) and _visible(doc, child)
                          and not (NON_PLAN.search(child.dxf.layer) or FACILITY_COMPONENT.search(child.dxf.layer))]
                outlines = [child for child in closed if OUTLINE.search(child.dxf.layer)]
                children = outlines or [child for child in closed if child.dxf.layer == '0']
            else:
                children = [child for child in block if child.dxf.layer == '0' and _is_closed(child)]
            if len(children) != 1 or entity.mcount != 1:
                continue
            entity = children[0]
            handles = [*handles, entity.dxf.handle]
        if (tuple(handles) in reviewed_paths or
                any(doc.entitydb[h].mcount != 1 for h in handles[:-1]) or
                (role == 'sign_graphic' and entity.dxftype() != 'HATCH')):
            continue
        if not _is_closed(entity):
            continue
        candidates.append((role, handles, {}))

    occupied = set(reviewed_paths)
    named_facilities = set()
    elements, _ = plan_elements(doc, records, reviewed_paths=reviewed_paths)
    for item in elements:
        if all(site.covers(Polygon([project(point) for point in ring])) for ring in item['rings']):
            occupied.add(tuple(item['rule']['path']))
            yield item['rule'], item['semantic'], item['rings']

    def admitted(rule):
        try:
            semantic, rings = footprint(doc, rule)
        except ValueError:
            return None
        if not rings or any(len(ring) < 3 for ring in rings):
            return None
        shapes = [Polygon([project(p) for p in ring]) for ring in rings]
        if all(shape.is_valid and shape.area > 0 and site.covers(shape) for shape in shapes):
            if rule["role"] in FACILITIES:
                shell = unary_union(shapes).normalize().wkb
                if shell in named_facilities:
                    return None
                named_facilities.add(shell)
            occupied.add(tuple(rule["path"]))
            return rule, semantic, rings

    for role, handles, evidence in candidates:
        if tuple(handles) not in occupied:
            accepted = admitted(dict(path=handles, role=role, name=names[role], color=colors[role], **evidence))
            if accepted:
                yield accepted

    building_outlines = []
    for entity in doc.modelspace().query("LWPOLYLINE POLYLINE"):
        name = _name(entity).replace("_", " ")
        if (_is_closed(entity) and BUILDING_LAYER.search(name) and not detail_role(name)
                and not (TITLE.search(name) or NON_PLAN.search(name) or PHASE.search(name)
                         or FACILITY_COMPONENT.search(name)) and _visible(doc, entity)):
            shape = Polygon([project(p) for p in cadpath.make_path(entity).flattening(.01, segments=8)])
            if shape.is_valid and shape.area > 0 and site.covers(shape):
                building_outlines.append((entity.dxf.handle, shape))
    for role, handles, evidence in _labeled_buildings(doc, occupied, project, building_outlines):
        accepted = admitted(dict(path=handles, role=role, name=names[role], color=colors[role], **evidence))
        if accepted:
            yield accepted

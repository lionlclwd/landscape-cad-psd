"""Classify landscape drawing evidence from DXF annotations, layers and geometry."""
import argparse
import collections
import hashlib
import json
import math
import re
import sys
import time
from pathlib import Path

import ezdxf
from ezdxf import bbox
from shapely.geometry import Point, box
from shapely.strtree import STRtree

from _io_utils import configure_utf8_stdio
from activity_palettes import PLAY_SURFACES, play_surface
from cad_scope import frame_regions, tree_scope
from grass_mounds import drawing_mounds, mound_record
from hardscape import FACILITIES, element_report, placed_details
from landscape_elements import ELEMENTS, GROUND_ELEMENTS, STEPS, element_hint
from recognize_sports_courts import UNIT_CODES, metric_scale, recognize as recognize_sports_courts, unit_review


CATEGORIES = {
    "主园路": r"主园路|景观主路|主环路|primary (?:park )?road",
    "次园路": r"次园路|景观次路|园路|步道|secondary path",
    "绿道跑道": r"慢跑道|塑胶跑道|健身步道|漫步道|慢行环路|慢行道|绿道|彩色步道|jogging|running track|greenway",
    "平台": r"平台|木平台|观景平台|亲水平台",
    "台阶": STEPS,
    "构架": r"廊架|花架|构架|亭|廊|棚架|pergola|canopy",
    "停车场": r"停车场|停车位|车位|停车区|泊位|parking",
    "活动区": r"活动区|活动场地|活动广场|健身区|儿童活动|游乐区|球场",
    "建筑轮廓线": r"建筑不可逾越线|建筑轮廓|建筑布置轮廓|building outline|building limit",
    "活动设施": r"活动设施|游乐设施|健身器材|儿童设施|滑梯|秋千|play equipment",
    "树木": r"乔木|树木|落叶乔木|常绿乔木|树位|树心|树木定位",
    "树丛": r"树丛|群植|群落|灌木|绿篱|地被|planting group",
    "主景树": r"主景树|景观树|中心树|焦点树",
    "孤植树": r"孤植树|孤植|独植树|solitary tree",
    "建筑": r"建筑(?!不可逾越线|轮廓|布置)|楼栋|房屋|房子|building",
    "古建筑": r"古建筑|传统建筑|中式建筑|寺庙|祠堂|古建",
    "现代建筑": r"现代建筑|现代风格建筑|商业建筑",
    "住宅小区": r"小区|住宅区|居住区|社区住宅|residential community",
    "异形建筑": r"异形建筑|曲面建筑|弧形建筑|自由曲面建筑",
    "湖泊": r"湖泊|湖|人工湖|景观湖",
    "河流": r"河流|河道|滨河|river",
    "溪流": r"溪流|小溪|溪涧|溪沟|水渠",
    "水体": r"水体|水面|水域|水景|池塘|水池|湿地",
    "假山": r"假山|山石景|叠石山",
    "置石": r"置石|景石|石景|散置石",
    "标识景墙": r"(?:logo|标识|标志|形象)\s*(?:景|挡土|挡)?墙|signage wall",
    "挡墙": r"挡土墙|挡墙|护坡墙|retaining wall",
    "石材铺装": r"(?:石材|花岗岩|青石|碎拼石|大理石)(?:板)?(?:铺装|铺地)|石板路|flagstone paving",
    "树池": r"树池|树穴|tree pit|tree planter",
    "地形": r"等高线|坡顶|坡脚|等高面|地形|contour|terrain",
}

ADMINISTRATIVE_TERMS = re.compile(
    r"规划|控制宽度|用地性质|容积率|建筑密度|建筑高度|退界|红线|地块|指标|论证报告|控制点坐标|国家高程基准|轮廓|界线|建筑布置|楼梯间",
    re.I,
)

LAYER_TERMS = {
    "主园路": r"主园路|景观主路|主环路|primary",
    "次园路": r"次园路|景观次路|园路|步道|secondary|path",
    "绿道跑道": r"慢跑|跑道|绿道|健身步道|漫步道|慢行环路|慢行道|jogging|track|greenway",
    "平台": r"平台|木平台|platform|deck",
    "台阶": STEPS,
    "构架": r"廊架|花架|构架|亭|棚架|pergola|canopy",
    "停车场": r"停车|车位|停车场|parking",
    "活动区": r"活动区|活动场地|广场|健身区|游乐区|活动面",
    "活动设施": r"活动设施|健身器材|游乐设施|滑梯|秋千",
    "树木": r"树|乔木|植物|tree|plant",
    "树丛": r"树丛|群植|灌木|地被|绿篱|planting",
    "建筑": r"建筑(?!不可逾越线|轮廓|布置)|楼栋|房屋|building",
    "水体": r"水体|水面|水域|水景|池塘|湿地|water",
    "假山": r"假山|叠石|山石",
    "置石": r"置石|景石|石景",
    "地形": r"等高|地形|高程|坡顶|坡脚|contour|elevation",
}

PLAY_LABELS = dict(PLAY_SURFACES.values())
CATEGORIES.update(PLAY_LABELS)
LAYER_TERMS.update(PLAY_LABELS)
for label, pattern, _, _ in FACILITIES.values():
    CATEGORIES[label] = pattern
    LAYER_TERMS[label] = pattern
for label, pattern, _ in GROUND_ELEMENTS.values():
    CATEGORIES[label] = pattern
    LAYER_TERMS[label] = pattern

ELEMENT_LABELS = {style[0] for style in ELEMENTS.values()}

MENTION_TERMS = dict(CATEGORIES)
MENTION_TERMS["地形"] = r"等高线|高程|标高|坡顶|坡脚|等高面|原始地形图|地形|contour|elevation|terrain"


def decode_text(value):
    try:
        repaired = value.encode("cp1252").decode("utf-8")
        if "�" not in repaired:
            return repaired
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return value


def normalized(value):
    return re.sub(r"\s+", " ", value).strip().casefold()


def is_object_label(value):
    text = normalized(value)
    if not text or len(text) > 24 or ADMINISTRATIVE_TERMS.search(text) or re.search(r"[（(][^）)]{3,}[）)]", text):
        return False
    return not re.search(r"[，。；：,;:]", text)


def matching_categories(evidence, text):
    match_text = normalized(text).replace('_', ' ')
    hint = element_hint(match_text)
    surface = play_surface(match_text)
    for category, pattern in evidence.items():
        if category in PLAY_LABELS:
            if surface and category == PLAY_SURFACES[surface][0]:
                yield category
        elif category in ELEMENT_LABELS:
            if hint and hint[0] in ELEMENTS and category == ELEMENTS[hint[0]][0]:
                yield category
        elif re.search(pattern, match_text, re.I):
            yield category


def add_evidence(bucket, evidence, text, confidence):
    for category in matching_categories(evidence, text):
        bucket[category][confidence].append(text)


def _dimension_geometric_length(dim):
    p2 = dim.dxf.get("defpoint2")
    p3 = dim.dxf.get("defpoint3")
    if p2 is None or p3 is None:
        return None
    dx = float(p3.x) - float(p2.x)
    dy = float(p3.y) - float(p2.y)
    dimtype = getattr(dim, "dimtype", 0) & 0x0F
    if dimtype == 1:
        return math.hypot(dx, dy)
    if dimtype == 0:
        angle_deg = float(dim.dxf.get("angle", 0.0) or 0.0)
        rad = math.radians(angle_deg)
        return abs(dx * math.cos(rad) + dy * math.sin(rad))
    return None


def verify_project_mapping(doc, dxf_path, mapping_path=None):
    candidate = Path(mapping_path) if mapping_path else (Path(dxf_path).parent / "项目映射.json")
    if not candidate.is_file():
        if mapping_path is not None:
            raise FileNotFoundError(f"Project mapping not found: {candidate}")
        return None
    cfg = json.loads(candidate.read_text(encoding="utf-8-sig"))
    mismatches = []
    if cfg.get("units") not in UNIT_CODES:
        mismatches.append("mapping must specify a supported model unit: " + ", ".join(UNIT_CODES))
    if cfg.get("source_dxf_sha256"):
        with Path(dxf_path).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != cfg["source_dxf_sha256"].lower():
                mismatches.append("DXF fingerprint differs from the reviewed project mapping")

    units_note_handle = cfg.get("units_note_handle")
    required_units_text = cfg.get("required_units_text")
    units_note_text = None
    units_note_matched = None
    if units_note_handle:
        note_entity = doc.entitydb.get(units_note_handle)
        if note_entity is None or note_entity.dxftype() not in ("TEXT", "MTEXT"):
            mismatches.append(f"units_note_handle {units_note_handle} missing or not TEXT/MTEXT")
            units_note_matched = False
        else:
            raw = note_entity.plain_text() if note_entity.dxftype() == "MTEXT" else note_entity.dxf.get("text", "")
            units_note_text = decode_text(raw).strip()
            if isinstance(required_units_text, str) and required_units_text.strip():
                units_note_matched = required_units_text in units_note_text
                if not units_note_matched:
                    mismatches.append(f"units_note_handle {units_note_handle} does not contain required text '{required_units_text}'")
            else:
                units_note_matched = False
                mismatches.append("units_note_handle requires non-empty required_units_text")

    dim_handles = list(cfg.get("dimension_handles") or [])
    expected_dims = cfg.get("expected_dimensions") or {}
    dim_checks = []
    controls = set()
    if not dim_handles:
        mismatches.append("mapping has no dimension_handles to verify")
    for handle in dim_handles:
        dim = doc.entitydb.get(handle)
        if dim is None or dim.dxftype() != "DIMENSION":
            mismatches.append(f"dimension handle {handle} missing or not DIMENSION")
            continue
        override = decode_text(dim.dxf.get("text", "") or "").strip()
        if override not in ("", "<>"):
            mismatches.append(f"dimension {handle} has overridden text '{override}'")
        try:
            actual = float(dim.dxf.actual_measurement)
        except (AttributeError, TypeError, ValueError):
            mismatches.append(f"dimension {handle} has invalid actual_measurement")
            continue
        if not math.isfinite(actual) or actual <= 0:
            mismatches.append(f"dimension {handle} measurement must be finite and positive")
            continue
        geom_len = _dimension_geometric_length(dim)
        geom_diff = abs(actual - geom_len) if geom_len is not None else None
        if geom_diff is None or not math.isfinite(geom_diff) or dim.dxf.owner != doc.modelspace().block_record_handle:
            mismatches.append(f"dimension {handle} is not a model-space linear or aligned control")
            continue
        endpoints = [(point.x, point.y) for point in (dim.dxf.defpoint2, dim.dxf.defpoint3)]
        if geom_diff > .001 or abs(actual - math.dist(*endpoints)) > .001:
            mismatches.append(f"dimension {handle} actual_measurement ({actual:.4f}) disagrees with defpoint geometry ({geom_len:.4f})")
        expected_val = expected_dims.get(handle) if isinstance(expected_dims, dict) else None
        if expected_val is not None:
            if not isinstance(expected_val, (int, float)) or isinstance(expected_val, bool) or not math.isfinite(expected_val) or expected_val <= 0:
                mismatches.append(f"dimension {handle} must have a positive numeric expected value")
            elif abs(actual - expected_val) > 0.01:
                mismatches.append(f"dimension {handle} actual ({actual:.4f}) disagrees with expected ({expected_val:.4f})")
            else:
                controls.add(tuple(sorted((round(point[0], 6), round(point[1], 6)) for point in endpoints)))
        dim_checks.append({
            "handle": handle,
            "actual_measurement": round(actual, 6),
            "defpoint_distance": round(geom_len, 6) if geom_len is not None else None,
            "geometry_diff": round(geom_diff, 6) if geom_diff is not None else None,
            "text_override": override or None,
        })

    if not units_note_handle:
        basis = cfg.get("units_basis")
        if not cfg.get("source_dxf_sha256") or not isinstance(basis, str) or not basis.strip() or len(controls) < 2:
            mismatches.append("A missing unit annotation requires a checked DXF fingerprint, unit basis and two independent verified dimensions.")

    frame_handles = list(cfg.get("frame_handles") or [])
    verified_frames = []
    frame_areas = {}
    if not isinstance(cfg.get("scope_to_frame", False), bool):
        mismatches.append("scope_to_frame must be true or false")
    if cfg.get("scope_to_frame") and not frame_handles:
        mismatches.append("scope_to_frame requires at least one closed model-space frame")
    for handle in frame_handles:
        frame = doc.entitydb.get(handle)
        if frame is None or frame.dxftype() not in ("LWPOLYLINE", "POLYLINE") or not getattr(frame, "is_closed", False):
            mismatches.append(f"frame handle {handle} missing or not a closed polyline")
        else:
            verified_frames.append(handle)
    if cfg.get("scope_to_frame") and not mismatches:
        try:
            frame_regions(doc, verified_frames, metric_scale(doc, cfg["units"])[0], areas=frame_areas)
        except ValueError as exc:
            mismatches.append(str(exc))

    return {
        "mapping_file": str(candidate.resolve()),
        "verified_units": cfg.get("units") if not mismatches else None,
        "units_note_handle": units_note_handle,
        "units_note": required_units_text,
        "units_note_matched": units_note_matched,
        "units_basis": cfg.get("units_basis"),
        "independent_expected_dimensions": len(controls),
        "dimension_handles": dim_handles,
        "dimension_values": [item["actual_measurement"] for item in dim_checks],
        "dimension_checks": dim_checks,
        "pixel_density": cfg.get("pixels_per_unit"),
        "frame_handles": verified_frames,
        "frame_areas_m2": frame_areas if not mismatches else {},
        "scope_to_frame": bool(cfg.get("scope_to_frame")),
        "tree_layers": [name for name, role in cfg.get("geometry_layers", {}).items() if role == "trees"],
        "status": "verified_against_project_mapping" if not mismatches else "verification_failed",
        "mismatches": mismatches,
    }


def _entity_bounds(entity, doc, bbox_cache, block_local_extents):
    kind = entity.dxftype()
    try:
        if kind == "CIRCLE":
            center = entity.dxf.center
            radius = abs(float(entity.dxf.radius))
            return box(center.x - radius, center.y - radius, center.x + radius, center.y + radius)
        if kind == "INSERT":
            block_name = entity.dxf.name
            if block_name not in block_local_extents:
                block = doc.blocks.get(block_name)
                block_local_extents[block_name] = bbox.extents(block, fast=True, cache=bbox_cache) if block is not None else None
            local_ext = block_local_extents[block_name]
            if local_ext is None or not local_ext.has_data:
                return None
            corners = local_ext.cube_vertices()
            instances = entity.multi_insert() if entity.mcount > 1 else (entity,)
            min_x = min_y = math.inf
            max_x = max_y = -math.inf
            for inst in instances:
                for pt in inst.matrix44().transform_vertices(corners):
                    if pt.x < min_x:
                        min_x = pt.x
                    if pt.x > max_x:
                        max_x = pt.x
                    if pt.y < min_y:
                        min_y = pt.y
                    if pt.y > max_y:
                        max_y = pt.y
            if math.isfinite(min_x):
                return box(min_x, min_y, max_x, max_y)
            return None
        if kind == "LWPOLYLINE":
            has_bulge = any(abs(p[4]) > 1e-9 for p in entity.get_points("xyseb"))
            if not has_bulge:
                pts = list(entity.get_points("xy"))
                if pts:
                    xs = [p[0] for p in pts]
                    ys = [p[1] for p in pts]
                    return box(min(xs), min(ys), max(xs), max(ys))
                return None
        ext = bbox.extents([entity], fast=True, cache=bbox_cache)
        if ext.has_data:
            return box(ext.extmin.x, ext.extmin.y, ext.extmax.x, ext.extmax.y)
    except (AttributeError, TypeError, ValueError):
        return None
    return None


def classify(dxf_path, mapping_path=None):
    started = time.perf_counter()
    source_bytes = Path(dxf_path).read_bytes()
    try:
        source_bytes.decode("utf-8")
        doc = ezdxf.readfile(dxf_path, encoding="utf-8")
    except UnicodeDecodeError:
        doc = ezdxf.readfile(dxf_path)
    read_seconds = time.perf_counter() - started
    modelspace = doc.modelspace()
    result = collections.defaultdict(lambda: collections.defaultdict(list))
    for category in CATEGORIES:
        result[category]
    labels = []
    layer_names = []
    text_sample = []
    label_entities = []
    annotation_mentions = collections.defaultdict(list)
    entity_types = collections.Counter()
    dimensions = []
    hatches = collections.Counter()
    blocks = collections.Counter()
    tree_symbol_candidates = 0
    closed_area_candidates = 0
    candidate_hatch_layers = collections.Counter()

    for layer in doc.layers:
        name = decode_text(layer.dxf.name)
        layer_names.append(name)
        add_evidence(result, LAYER_TERMS, name, "layer")

    for entity in modelspace:
        kind = entity.dxftype()
        layer = decode_text(entity.dxf.layer)
        entity_types[kind] += 1
        if kind in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF"):
            raw = entity.plain_text() if kind == "MTEXT" else entity.dxf.get("text", "")
            text = decode_text(raw).strip()
            if text:
                row = {"handle": entity.dxf.handle, "layer": layer, "text": text}
                labels.append(row)
                label_entities.append(entity)
                if len(text_sample) < 200:
                    text_sample.append(text)
                for fragment in re.split(r"[\r\n]+", text):
                    fragment = fragment.strip()
                    if fragment and len(fragment) <= 160:
                        matched_categories = [category for category, pattern in MENTION_TERMS.items()
                                              if re.search(pattern, fragment, re.I)]
                        for category in matched_categories:
                            annotation_mentions[category].append(fragment)
                        if is_object_label(fragment):
                            add_evidence(result, CATEGORIES, fragment, "annotation")
        elif kind == "DIMENSION":
            override = decode_text(entity.dxf.get("text", "") or "").strip()
            try:
                measurement = float(entity.dxf.actual_measurement)
            except (AttributeError, TypeError, ValueError):
                measurement = None
            dimensions.append({"handle": entity.dxf.handle, "layer": layer,
                               "measurement": measurement, "text_override": override or None})
        elif kind == "HATCH":
            hatches[decode_text(entity.dxf.get("pattern_name", ""))] += 1
            candidate_hatch_layers[layer] += 1
        elif kind == "INSERT":
            name = decode_text(entity.dxf.get("name", ""))
            blocks[(layer, name)] += 1
            add_evidence(result, CATEGORIES, name, "block_name")
            if re.search(r"tree|plant|樹|树|乔木", name, re.I):
                tree_symbol_candidates += 1
        elif kind in ("CIRCLE", "LWPOLYLINE", "POLYLINE"):
            name = layer.casefold()
            if kind == "CIRCLE" and re.search(r"tree|plant|树|植物", name, re.I):
                tree_symbol_candidates += 1
            if kind != "CIRCLE" and getattr(entity, "closed", False):
                closed_area_candidates += 1

    source_geometry = verify_project_mapping(doc, dxf_path, mapping_path=mapping_path)

    for row in dimensions:
        if row["text_override"]:
            add_evidence(result, CATEGORIES, row["text_override"], "dimension_annotation")
        add_evidence(result, LAYER_TERMS, row["layer"], "dimension_layer")

    confirmed = {}
    inferred = {}
    review = []
    for category, evidence in result.items():
        high_confidence = evidence["annotation"] + evidence["dimension_annotation"]
        medium_confidence = evidence["layer"] + evidence["dimension_layer"] + evidence["block_name"]
        if high_confidence:
            confirmed[category] = {"evidence": list(dict.fromkeys(high_confidence[:30])),
                                   "source_count": len(high_confidence),
                                   "meaning": "short object-style category label candidate; associated geometry and project context still need verification"}
        if medium_confidence:
            inferred[category] = {"evidence": list(dict.fromkeys(medium_confidence[:30])),
                                  "source_count": len(medium_confidence)}
        if not high_confidence:
            review.append(category)

    drawing_type = []
    if labels:
        drawing_type.append("contains readable annotations")
    if dimensions:
        drawing_type.append("contains dimension entities")
    if hatches:
        drawing_type.append("contains filled regions")
    if blocks:
        drawing_type.append("contains reusable block symbols")
    if entity_types.get("DIMENSION", 0) >= 5 and entity_types.get("HATCH", 0) >= 5:
        drawing_type.append("composite design or construction drawing candidate")
    elif entity_types.get("HATCH", 0) >= 5 and entity_types.get("INSERT", 0) >= 5:
        drawing_type.append("landscape/site plan candidate")

    known_plan_layers = {"yyy项目范围", "yyy分区", "yyy铺装", "yyy绿化", "yyy景观", "植物", "hyd", "ter"}
    present_plan_layers = [layer for layer in layer_names if layer.casefold() in known_plan_layers]
    if len(present_plan_layers) >= 5:
        drawing_type.append("景观方案/场地综合图")
    if any(re.search(r"给排水|雨水|污水|电气|管线|照明", label["text"]) for label in labels):
        drawing_type.append("包含工程专业标注，可能为综合总图")

    def point_of(entity):
        if entity.dxftype() == "TEXT":
            value = entity.dxf.get("insert")
        elif entity.dxftype() == "MTEXT":
            value = entity.dxf.get("insert")
        elif entity.dxftype() in ("ATTRIB", "ATTDEF"):
            value = entity.dxf.get("insert")
        else:
            return None
        return (float(value.x), float(value.y)) if value is not None else None

    candidate_label_matches = collections.defaultdict(list)
    mention_geometry_candidates = collections.defaultdict(list)
    labeled_geometry = collections.defaultdict(list)

    spatial_features = []
    spatial_bounds = []
    bbox_cache = bbox.Cache()
    block_local_extents = {}
    for feature in modelspace:
        if feature.dxftype() not in {"INSERT", "HATCH", "LWPOLYLINE", "POLYLINE", "CIRCLE", "SOLID", "3DFACE"}:
            continue
        bounds = _entity_bounds(feature, doc, bbox_cache, block_local_extents)
        if bounds is not None:
            spatial_features.append(feature)
            spatial_bounds.append(bounds)
    geometry_tree = STRtree(spatial_bounds) if spatial_bounds else None

    for label, entity in zip(labels, label_entities):
        point = point_of(entity)
        if point is None:
            continue
        label_text = label["text"]
        matched_categories = list(matching_categories(CATEGORIES, label_text))
        if matched_categories and not is_object_label(label_text):
            if geometry_tree is not None:
                label_point = Point(point)
                feature_index = int(geometry_tree.nearest(label_point))
                feature = spatial_features[feature_index]
                distance = label_point.distance(spatial_bounds[feature_index])
                entry = {
                    "label_handle": entity.dxf.handle,
                    "label": label_text,
                    "nearest_geometry_handle": feature.dxf.handle,
                    "geometry_layer": decode_text(feature.dxf.layer),
                    "geometry_type": feature.dxftype(),
                    "distance_drawing_units": round(distance, 4),
                    "status": "context-mention nearest candidate; not an object label or semantic association",
                }
                for category in matched_categories:
                    mention_geometry_candidates[category].append(entry)
            continue
        if not matched_categories:
            continue
        if geometry_tree is None:
            continue
        label_point = Point(point)
        feature_index = int(geometry_tree.nearest(label_point))
        feature = spatial_features[feature_index]
        distance = label_point.distance(spatial_bounds[feature_index])
        entry = {
            "label_handle": entity.dxf.handle,
            "label": label_text,
            "label_layer": label["layer"],
            "nearest_geometry_handle": feature.dxf.handle,
            "geometry_layer": decode_text(feature.dxf.layer),
            "geometry_type": feature.dxftype(),
            "centroid_distance_drawing_units": round(distance, 4),
            "status": "nearest-geometry candidate; not semantically verified",
        }
        for category in matched_categories:
            candidate_label_matches[category].append(entry)
            if len(candidate_label_matches[category]) <= 10:
                labeled_geometry[category].append(feature.dxf.handle)

    hardscape = placed_details(doc)
    declared_unit = {1: "in", 2: "ft", 4: "mm", 5: "cm", 6: "m"}.get(doc.units)
    mapping = source_geometry or {}
    verified = mapping.get("status") == "verified_against_project_mapping"
    mapped_unit = mapping.get("verified_units") if verified else None
    if mapped_unit not in ("mm", "cm", "m", "ft", "in"):
        mapped_unit = None
    inferred_unit = mapped_unit or declared_unit
    frame_handles = mapping.get("frame_handles", []) if verified and mapping.get("scope_to_frame") else []
    elements = element_report(doc, hardscape, frame_regions(doc, frame_handles), bool(mapping and not verified))
    elements['scope_frames'] = frame_handles
    scoped_trees = None
    if frame_handles and mapping["tree_layers"] and inferred_unit:
        scoped_trees = tree_scope(doc, frame_handles, mapping["tree_layers"], metric_scale(doc, inferred_unit)[0])
    try:
        if mapping and not verified:
            raise ValueError("; ".join(mapping["mismatches"]))
        court_scan = recognize_sports_courts(doc, unit=mapped_unit, frame_handles=frame_handles)
        sports_courts = {
            "scan_status": "evaluated",
            "count": court_scan["count"],
            "review_count": len(court_scan.get("review_candidates") or []),
            "review_candidates": [
                {"playing_area": item["playing_area"], "status": item["status"], "label_conflict": item["label_conflict"]}
                for item in court_scan.get("review_candidates", [])
            ],
            "unit_source": "verified_project_mapping" if mapped_unit else court_scan.get("unit_source"),
            "declared_unit": declared_unit,
            "effective_unit": inferred_unit,
            "unit_conflict": bool(mapped_unit and declared_unit and mapped_unit != declared_unit),
            "scope_frames": frame_handles,
            "schematic_count": sum(item["status"] == "identified_schematic" for item in court_scan["courts"]),
            "types": [c["type"] for c in court_scan.get("courts") or []],
            "courts": [
                {
                    "type": c["type"],
                    "label": c["label"],
                    "status": c["status"],
                    "playing_area": c["playing_area"],
                    "evidence": c.get("candidates", []),
                    "coincident_frames": c.get("coincident_frames", []),
                    "enclosures": c.get("enclosures", []),
                    "recommended_palette": c.get("recommended_palette"),
                }
                for c in court_scan.get("courts") or []
            ],
        }
    except Exception as exc:
        sports_courts = {"count": 0, "review_count": 0, "types": [], "courts": [], "error": str(exc),
                         "scan_status": "invalid_mapping" if mapping and not verified else "not_evaluated"}
    if not mapping and not sports_courts["count"]:
        review_units = unit_review(doc)
        if review_units:
            sports_courts["scan_status"] = "check_units"
            sports_courts["unit_review"] = review_units
    mounds=[]
    mound_status='check_units'
    if mapping and not verified:
        mound_status='invalid_mapping'
    elif inferred_unit and sports_courts['scan_status']!='check_units':
        scale=metric_scale(doc,inferred_unit)[0]
        mounds=[mound_record(layer,levels) for layer,levels in drawing_mounds(doc,scale,frame_handles)]
        mound_status='evaluated'
    total_seconds = time.perf_counter() - started
    report = {
        "source_dxf": str(Path(dxf_path).resolve()),
        "dxf_version": doc.dxfversion,
        "units_code": doc.units,
        "performance": {
            "dxf_read_seconds": round(read_seconds, 3),
            "analysis_seconds": round(total_seconds - read_seconds, 3),
            "total_seconds": round(total_seconds, 3),
            "cached_block_definitions": len(block_local_extents),
            "indexed_spatial_features": len(spatial_features),
        },
        "drawing_type_candidates": drawing_type,
        "model_entity_count": sum(entity_types.values()),
        "entity_type_counts": dict(entity_types),
        "layer_count": len(layer_names),
        "dimension_count": len(dimensions),
        "text_count": len(labels),
        "text_sample": list(dict.fromkeys(text_sample))[:60],
        "hatch_patterns": dict(hatches),
        "block_count": sum(blocks.values()),
        "top_block_symbols": [{"layer": layer, "name": name, "count": count}
                              for (layer, name), count in blocks.most_common(40)],
        "tree_symbol_candidates": tree_symbol_candidates,
        "mapped_tree_scope": scoped_trees,
        "closed_area_candidates": closed_area_candidates,
        "hatch_entity_counts_by_layer": dict(candidate_hatch_layers),
        "source_geometry_calibration": source_geometry,
        "classification": {
            "placed_hardscape_candidates": hardscape,
            "landscape_elements": elements,
            "grass_mounds": dict(scan_status=mound_status,count=len(mounds),items=mounds,scope_frames=frame_handles),
            "sports_courts": sports_courts,
            "annotation_categories_present": confirmed,
            "layer_or_block_inferred": inferred,
            "annotation_context_mentions": {
                category: {"evidence": list(dict.fromkeys(texts[:30])),
                           "source_count": len(texts),
                           "meaning": "category term occurs in prose or administrative annotation; does not establish a designed object"}
                for category, texts in annotation_mentions.items()
                if texts
            },
            "needs_visual_review": review,
            "object_geometry_association": "not_established_by_keyword_presence",
            "object_label_categories_need_spatial_review": list(confirmed),
            "annotation_semantics": "short object-style category label candidate; geometry and drawing context still need spatial verification",
            "label_geometry_candidates": {key: value[:30] for key, value in candidate_label_matches.items()},
            "context_mention_geometry_candidates": {key: value[:30] for key, value in mention_geometry_candidates.items()},
            "geometry_handles_near_labels": {key: list(dict.fromkeys(value)) for key, value in labeled_geometry.items()},
        },
        "limitations": [
            "DXF feature classification is an intake aid and has no measured accuracy guarantee.",
            "Geometry-only objects stay unclassified until independently reviewed.",
            "A tree circle or block symbol does not establish species or surveyed crown size.",
            "A drawing category does not establish regulatory compliance.",
        ],
    }
    return report


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dxf", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--mapping", type=Path, help="Optional explicit project mapping JSON for geometry calibration.")
    args = parser.parse_args()
    report = classify(args.dxf, mapping_path=args.mapping)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    if args.output:
        sports = report["classification"]["sports_courts"]
        elements = report['classification']['landscape_elements']
        print(json.dumps({"output": str(args.output.resolve()),
                          "drawing_type_candidates": report["drawing_type_candidates"],
                          "entity_count": report["model_entity_count"],
                          "annotation_categories_present": len(report["classification"]["annotation_categories_present"]),
                          "inferred_categories": len(report["classification"]["layer_or_block_inferred"]),
                          "needs_visual_review": len(report["classification"]["needs_visual_review"]),
                          "grass_mound_count": report["classification"]["grass_mounds"]["count"],
                          "grass_mound_scan_status": report["classification"]["grass_mounds"]["scan_status"],
                          "landscape_element_footprints": elements['by_role'],
                          "landscape_element_review_count": elements['review_count'],
                          "landscape_element_scan_status": elements['scan_status'],
                          "sports_courts_count": (report["classification"].get("sports_courts") or {}).get("count", 0),
                          "sports_court_types": (report["classification"].get("sports_courts") or {}).get("types", []),
                          "sports_court_scan_status": sports["scan_status"],
                          "schematic_courts": sports.get("schematic_count", 0),
                          "court_unit_conflict": sports.get("unit_conflict"),
                          "unit_review": sports.get("unit_review"),
                          "mapped_tree_count": (report["mapped_tree_scope"] or {}).get("count"),
                          "performance": report["performance"],
                          "calibration_status": (report["source_geometry_calibration"] or {}).get("status")}, ensure_ascii=False))
    else:
        print(text)


if __name__ == "__main__":
    main()

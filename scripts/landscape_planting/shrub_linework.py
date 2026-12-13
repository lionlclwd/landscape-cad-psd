"""Draw layered shrub groups on registered planting parcels. The JSON entry point uses metres."""
import argparse
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

import ezdxf
import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, shape
from shapely.geometry.polygon import orient
from shapely.ops import nearest_points, polygonize, substring, unary_union

import outer_shrub_curve as osc
from .ground_patterns import polygons
from .spline_data import spline_data
from .turtleback import subdivisions, value

LIBRARY = json.loads((Path(__file__).resolve().parents[2] / "references/zw-shrub-strokes.json").read_text("utf8"))
DEFAULT_BAND_WIDTHS_M = (1.20, 0.95, 0.85, 0.80, 0.75)
DIVIDER_MODES = ("manual", "auto", "hybrid")
OUTER_OPTIONS = {"outer_style": osc.parse_outer_style, "outer_scene": osc.parse_outer_style,
                 "outer_end_style": osc.parse_outer_end_style, "outer_curb_join": osc.parse_outer_curb_join}


def parse_shrub_layers_option(raw):
    """Parse user-adjustable shrub layer count (int >= 1 or 'auto')."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError("shrub_layers 须为正整数或 'auto'")
    if isinstance(raw, int):
        if raw < 1:
            raise ValueError("shrub_layers 至少为 1 层")
        return raw
    if isinstance(raw, str):
        text = raw.strip().lower()
        if not text:
            return None
        if text == "auto":
            return "auto"
        if text.isdigit():
            val = int(text)
            if val < 1:
                raise ValueError("shrub_layers 至少为 1 层")
            return val
    raise ValueError(f"无效的 shrub_layers 参数：{raw!r}，请填正整数（如 1/2/3/4）或 'auto'")


def parse_shrub_widths_option(raw):
    """Parse user-adjustable band widths from list, float, or comma-separated string."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        if not math.isfinite(val) or val <= 0:
            raise ValueError("灌木带宽须为正数")
        return [val]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if text.lower() in ("none", "0", "single"):
            return []
        parts = [item.strip() for item in text.split(",") if item.strip()]
        vals = [float(item) for item in parts]
        if any(not math.isfinite(v) or v <= 0 for v in vals):
            raise ValueError("灌木带宽列表中每项须为正数")
        return vals
    if isinstance(raw, (list, tuple)):
        vals = [float(item) for item in raw]
        if any(not math.isfinite(v) or v <= 0 for v in vals):
            raise ValueError("灌木带宽列表中每项须为正数")
        return vals
    raise ValueError(f"无效的灌木带宽参数：{raw!r}")


def parse_group_layers_option(raw):
    """Parse per-group layer overrides like 'G1=4,G2=3,G3=2' or {'G1': 4, 'G3': 'auto'}."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return {str(k).strip(): parse_shrub_layers_option(v) for k, v in raw.items() if str(k).strip()}
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        result = {}
        for token in text.replace(";", ",").split(","):
            item = token.strip()
            if not item:
                continue
            if "=" not in item:
                raise ValueError(f"group_layers 格式应为 'G1=4,G2=3'，收到：{item!r}")
            key, val = item.split("=", 1)
            key = key.strip()
            if not key:
                raise ValueError(f"group_layers 缺少组团编号：{item!r}")
            result[key] = parse_shrub_layers_option(val.strip())
        return result
    raise ValueError(f"无效的 group_layers 参数：{raw!r}")


def parse_group_widths_option(raw):
    """Parse per-group band widths like 'G1=1.15/0.95/0.80;G3=1.05' or {'G1': [1.15, 0.95, 0.80]}."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return {str(k).strip(): parse_shrub_widths_option(v) for k, v in raw.items() if str(k).strip()}
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        result = {}
        for token in text.split(";"):
            item = token.strip()
            if not item:
                continue
            if "=" not in item:
                raise ValueError(f"group_widths 格式应为 'G1=1.15/0.95/0.80;G3=1.05'，收到：{item!r}")
            key, val = item.split("=", 1)
            key = key.strip()
            if not key:
                raise ValueError(f"group_widths 缺少组团编号：{item!r}")
            result[key] = parse_shrub_widths_option(val.strip().replace("/", ","))
        return result
    raise ValueError(f"无效的 group_widths 参数：{raw!r}")


def _native_source(outer):
    if not isinstance(outer, dict):
        return None
    if "vertices_xyb_m" in outer:
        vertices = np.asarray(outer["vertices_xyb_m"], dtype=float)
        if vertices.ndim != 2 or vertices.shape[1] != 3 or len(vertices) < 2 or not np.isfinite(vertices).all():
            raise ValueError("vertices_xyb_m 须为有效的闭合圆弧顶点序列 [x, y, bulge]")
    elif "source" in outer:
        row = LIBRARY["outlines"][outer["source"]]
        scale = outer["length"] / row["length_m"]
        if not math.isclose(scale, outer["width"] / row["width_m"], rel_tol=1e-12) or not 0 < scale < math.inf:
            return None
        angle = math.radians(outer.get("angle", 0))
        rotation = np.array([[math.cos(angle), math.sin(angle)], [-math.sin(angle), math.cos(angle)]])
        vertices = np.array(row["vertices_xyb_m"], dtype=float)
        vertices[:, :2] = vertices[:, :2] * scale @ rotation + outer["center"]
    else:
        return None
    chords = np.roll(vertices[:, :2], -1, axis=0) - vertices[:, :2]
    vertices = vertices[np.linalg.norm(chords, axis=1) >= 1e-9]
    if len(vertices) < 2:
        raise ValueError("母线含重合的 CAD 顶点")
    return list(map(tuple, vertices.tolist()))


def _mother_geometry(domain, outer, tolerance):
    native = _native_source(outer)
    if native:
        mother = Polygon(osc.sample_ring(native, min(.00025, tolerance * .15)))
        if not mother.is_valid or mother.is_empty or mother.area <= 0:
            raise ValueError("CAD 母线自交或未围成有效种植面")
        return mother
    if isinstance(outer, dict) and "frontage" in outer:
        return frontage_outline(domain, outer, tolerance)
    if isinstance(outer, dict) and outer.get("type") == "Polygon":
        mother = shape(outer)
        if not mother.is_valid or mother.is_empty:
            raise ValueError("整块种植岛需要有效的闭合边界")
        return mother
    return Stroke.build(outer, tolerance).surface


def recommend_shrub_layers_for_width(width_m, *, max_layers=None):
    """Recommend total shrub layers (including core) from max inscribed width W."""
    if width_m < 1.8:
        layers = 1
    elif width_m < 3.5:
        layers = 2
    elif width_m < 8.5:
        layers = 3
    else:
        layers = 4
    if max_layers is not None:
        layers = min(layers, max(1, int(max_layers)))
    return layers


def _pick_first(*values):
    for val in values:
        if val is not None:
            return val
    return None


def resolve_shrub_linework_spec(domain, spec, brief=None, overrides=None, tolerance=0.003, group_id=None):
    """Merge per-group CLI, global CLI, group-level and brief settings for freely adjustable shrub linework."""
    brief_cfg = (brief.get("shrub_linework") or {}) if isinstance(brief, dict) else {}
    override_cfg = overrides or {}
    resolved_gid = group_id if group_id is not None else spec.get("id")
    brief_group_ov = (
        ((brief_cfg.get("group_overrides") or {}).get(resolved_gid) or {})
        if resolved_gid is not None
        else {}
    )
    cli_group_ov = (
        ((override_cfg.get("group_overrides") or {}).get(resolved_gid) or {})
        if resolved_gid is not None
        else {}
    )

    orig_widths = [float(w) for w in spec.get("widths_m", [])]
    orig_offsets = len(orig_widths)

    cli_group_layers = _pick_first(cli_group_ov.get("shrub_layers"), cli_group_ov.get("layer_count"))
    override_layers = _pick_first(override_cfg.get("shrub_layers"), override_cfg.get("layer_count"))
    spec_layers = _pick_first(spec.get("shrub_layers"), spec.get("layer_count"))
    brief_group_layers = _pick_first(brief_group_ov.get("shrub_layers"), brief_group_ov.get("layer_count"))
    brief_layers = _pick_first(brief_cfg.get("shrub_layers"), brief_cfg.get("layer_count"))

    cli_group_widths_raw = _pick_first(cli_group_ov.get("widths_m"), cli_group_ov.get("shrub_widths_m"))
    override_widths_raw = _pick_first(override_cfg.get("widths_m"), override_cfg.get("shrub_widths_m"))
    spec_widths_raw = spec.get("widths_m") if "widths_m" in spec else spec.get("shrub_widths_m")
    brief_group_widths_raw = _pick_first(brief_group_ov.get("widths_m"), brief_group_ov.get("shrub_widths_m"))
    brief_widths_raw = _pick_first(brief_cfg.get("widths_m"), brief_cfg.get("shrub_widths_m"))

    if cli_group_widths_raw is not None and cli_group_layers is None:
        raw_layers = None
    elif override_widths_raw is not None and cli_group_layers is None and override_layers is None:
        raw_layers = None
    else:
        raw_layers = _pick_first(
            cli_group_layers,
            override_layers,
            spec_layers,
            brief_group_layers,
            brief_layers,
        )
    requested_layers = parse_shrub_layers_option(raw_layers)

    explicit_widths_source = None
    explicit_widths_raw = None
    if cli_group_widths_raw is not None:
        base_widths = parse_shrub_widths_option(cli_group_widths_raw)
        explicit_widths_source = "cli_group"
        explicit_widths_raw = cli_group_widths_raw
    elif override_widths_raw is not None:
        base_widths = parse_shrub_widths_option(override_widths_raw)
        explicit_widths_source = "override"
        explicit_widths_raw = override_widths_raw
    elif spec_widths_raw is not None:
        base_widths = parse_shrub_widths_option(spec_widths_raw)
        explicit_widths_source = "spec"
        explicit_widths_raw = spec_widths_raw
    elif brief_group_widths_raw is not None:
        base_widths = parse_shrub_widths_option(brief_group_widths_raw)
        explicit_widths_source = "brief_group"
        explicit_widths_raw = brief_group_widths_raw
    elif brief_widths_raw is not None:
        base_widths = parse_shrub_widths_option(brief_widths_raw)
        explicit_widths_source = "brief"
        explicit_widths_raw = brief_widths_raw
    else:
        base_widths = []

    band_scale_raw = _pick_first(
        cli_group_ov.get("band_scale"),
        override_cfg.get("band_scale"),
        spec.get("band_scale"),
        brief_group_ov.get("band_scale"),
        brief_cfg.get("band_scale"),
        1.0,
    )
    band_scale = float(band_scale_raw)
    if not math.isfinite(band_scale) or band_scale <= 0:
        raise ValueError("band_scale 须为正数")

    max_layers_raw = _pick_first(
        cli_group_ov.get("max_layers"),
        override_cfg.get("max_layers"),
        spec.get("max_layers"),
        brief_group_ov.get("max_layers"),
        brief_cfg.get("max_layers"),
    )
    max_layers = int(max_layers_raw) if max_layers_raw is not None else None

    resolved_layers = requested_layers
    if requested_layers == "auto":
        mother = _mother_geometry(domain, spec["outer"], tolerance)
        clipped = polygonal(mother.intersection(domain))
        parts = list(polygons(clipped))
        width_m = max((2.0 * shapely.maximum_inscribed_circle(p, tolerance=0.05).length for p in parts), default=0.0)
        resolved_layers = recommend_shrub_layers_for_width(width_m, max_layers=max_layers)

    if resolved_layers is not None:
        target_offsets = max(0, int(resolved_layers) - 1)
        if target_offsets == 0:
            widths = []
        elif len(base_widths) == 1 and explicit_widths_source in ("cli_group", "override", "brief_group", "brief") and isinstance(
            explicit_widths_raw, (int, float)
        ):
            widths = [base_widths[0]] * target_offsets
        elif len(base_widths) >= target_offsets:
            widths = list(base_widths[:target_offsets])
        else:
            widths = list(base_widths)
            while len(widths) < target_offsets:
                idx = len(widths)
                if not base_widths and idx < len(DEFAULT_BAND_WIDTHS_M):
                    widths.append(DEFAULT_BAND_WIDTHS_M[idx])
                else:
                    prev = widths[-1] if widths else DEFAULT_BAND_WIDTHS_M[0]
                    widths.append(round(max(0.75, prev * 0.90), 3))
    else:
        widths = list(base_widths)

    if band_scale != 1.0 and widths:
        widths = [round(w * band_scale, 4) for w in widths]

    adjusted = bool(
        requested_layers is not None
        or cli_group_widths_raw is not None
        or override_widths_raw is not None
        or brief_group_widths_raw is not None
        or brief_widths_raw is not None
        or band_scale != 1.0
    )

    cli_return_radii = _pick_first(cli_group_ov.get("return_radii_m"), override_cfg.get("return_radii_m"))
    return_radii = _pick_first(
        cli_return_radii,
        spec.get("return_radii_m"),
        brief_group_ov.get("return_radii_m"),
        brief_cfg.get("return_radii_m"),
    )
    if return_radii is not None:
        return_radii = [float(r) for r in return_radii]
        if adjusted:
            if len(return_radii) > len(widths):
                return_radii = return_radii[: len(widths)]
            elif len(return_radii) < len(widths):
                return_radii = list(return_radii) + [round(w * 0.7, 4) for w in widths[len(return_radii) :]]
            if band_scale != 1.0 and cli_return_radii is None:
                return_radii = [round(r * band_scale, 4) for r in return_radii]
            if cli_return_radii is None and explicit_widths_source in ("cli_group", "override", "brief_group", "brief"):
                return_radii = [round(min(r, w * 0.82), 4) for r, w in zip(return_radii, widths)]
            elif cli_return_radii is None:
                return_radii = [round(min(r, w * 0.88), 4) for r, w in zip(return_radii, widths)]

    outer_radius = _pick_first(
        cli_group_ov.get("outer_radius_m"),
        override_cfg.get("outer_radius_m"),
        spec.get("outer_radius_m"),
        brief_group_ov.get("outer_radius_m"),
        brief_cfg.get("outer_radius_m"),
    )
    min_area = _pick_first(
        cli_group_ov.get("min_component_area_m2"),
        override_cfg.get("min_component_area_m2"),
        spec.get("min_component_area_m2"),
        brief_group_ov.get("min_component_area_m2"),
        brief_cfg.get("min_component_area_m2"),
    )
    min_width = _pick_first(
        cli_group_ov.get("min_component_width_m"),
        override_cfg.get("min_component_width_m"),
        spec.get("min_component_width_m"),
        brief_group_ov.get("min_component_width_m"),
        brief_cfg.get("min_component_width_m"),
    )

    auto_dividers_flag = _pick_first(
        cli_group_ov.get("auto_dividers"),
        override_cfg.get("auto_dividers"),
        spec.get("auto_dividers"),
        brief_group_ov.get("auto_dividers"),
        brief_cfg.get("auto_dividers"),
    )
    raw_divider_mode = _pick_first(
        cli_group_ov.get("divider_mode"),
        override_cfg.get("divider_mode"),
        spec.get("divider_mode"),
        brief_group_ov.get("divider_mode"),
        brief_cfg.get("divider_mode"),
    )
    divider_spacing = _pick_first(
        cli_group_ov.get("divider_spacing_m"),
        override_cfg.get("divider_spacing_m"),
        spec.get("divider_spacing_m"),
        brief_group_ov.get("divider_spacing_m"),
        brief_cfg.get("divider_spacing_m"),
    )
    dividers_per_band = _pick_first(
        cli_group_ov.get("dividers_per_band"),
        override_cfg.get("dividers_per_band"),
        spec.get("dividers_per_band"),
        brief_group_ov.get("dividers_per_band"),
        brief_cfg.get("dividers_per_band"),
    )
    sagitta_ratio = float(
        _pick_first(
            cli_group_ov.get("divider_sagitta_ratio"),
            override_cfg.get("divider_sagitta_ratio"),
            spec.get("divider_sagitta_ratio"),
            brief_group_ov.get("divider_sagitta_ratio"),
            brief_cfg.get("divider_sagitta_ratio"),
            0.13,
        )
    )
    if not math.isfinite(sagitta_ratio) or not 0 < sagitta_ratio < 0.48:
        raise ValueError("divider_sagitta_ratio 须在 (0, 0.48) 区间内")
    divider_lead = float(
        _pick_first(
            cli_group_ov.get("divider_lead"),
            override_cfg.get("divider_lead"),
            spec.get("divider_lead"),
            brief_group_ov.get("divider_lead"),
            brief_cfg.get("divider_lead"),
            0.22,
        )
    )
    if divider_spacing is not None:
        divider_spacing = float(divider_spacing)
        if not math.isfinite(divider_spacing) or divider_spacing <= 0:
            raise ValueError("divider_spacing_m 须为正数")

    has_manual_dividers = bool(spec.get("dividers"))
    if auto_dividers_flag is True:
        divider_mode = "auto"
        adjusted = True
    elif auto_dividers_flag is False:
        divider_mode = "manual"
    elif raw_divider_mode is not None:
        if raw_divider_mode not in DIVIDER_MODES:
            raise ValueError(f"divider_mode 须为 {DIVIDER_MODES} 之一")
        divider_mode = raw_divider_mode
        if divider_mode != "manual":
            adjusted = True
    elif divider_spacing is not None or dividers_per_band is not None:
        divider_mode = "auto"
        adjusted = True
    elif adjusted and len(widths) > orig_offsets and has_manual_dividers:
        divider_mode = "hybrid"
    elif adjusted and not has_manual_dividers and len(widths) > 0:
        divider_mode = "auto"
    else:
        divider_mode = "manual"

    return {
        "widths_m": widths,
        "outer_options": {key: parse(_pick_first(*(cfg.get(key) for cfg in (
            cli_group_ov, override_cfg, spec, brief_group_ov, brief_cfg)))) for key, parse in OUTER_OPTIONS.items()},
        "return_radii_m": return_radii,
        "outer_radius_m": outer_radius,
        "min_component_area_m2": min_area,
        "min_component_width_m": min_width,
        "requested_layers": requested_layers,
        "resolved_target_layers": len(widths) + 1,
        "band_scale": band_scale,
        "divider_mode": divider_mode,
        "divider_spacing_m": divider_spacing,
        "dividers_per_band": dividers_per_band,
        "divider_sagitta_ratio": sagitta_ratio,
        "divider_lead": divider_lead,
        "adjusted": adjusted,
    }


def station_controls(stations):
    points = np.asarray(stations, dtype=float)
    if points.ndim != 2 or points.shape[1] != 2 or len(points) < 3 or not np.isfinite(points).all():
        raise ValueError("灌丛自由边至少需要三个有效的二维落笔点")
    if np.array_equal(points[0], points[-1]):
        points = points[:-1]
    before, after = np.roll(points, 1, axis=0), np.roll(points, -1, axis=0)
    previous = np.sqrt(np.linalg.norm(points-before, axis=1))[:, None]
    following = np.roll(previous, -1, axis=0)
    if len(points) < 3 or previous.min() <= 1e-10:
        raise ValueError("相邻灌木线落笔点重合")
    tangents = ((points-before)*following/previous + (after-points)*previous/following) / (previous+following)
    return np.stack((points, points+tangents*following/3,
                     after-np.roll(tangents, -1, axis=0)*following/3, after), axis=1)


def bulge_controls(a, b, bulge, tolerance):
    chord = b-a
    if abs(bulge)*np.linalg.norm(chord)/2 <= tolerance:
        return [np.array([a, a+chord/3, b-chord/3, b])]
    center = (a+b)/2 + np.array([-chord[1], chord[0]])*(1-bulge**2)/(4*bulge)
    radius = np.linalg.norm(a-center)
    turn = 4*math.atan(bulge)
    count = max(1, math.ceil(abs(turn)/(math.pi/4)))
    # A cubic approximation of a circular arc has radial error below r * angle^6 / 40000 for <=45°.
    while radius*(abs(turn)/count)**6/40000 > tolerance:
        count *= 2
    angles = np.linspace(math.atan2(a[1]-center[1], a[0]-center[0]),
                         math.atan2(a[1]-center[1], a[0]-center[0])+turn, count+1)
    dirs = np.column_stack((np.cos(angles), np.sin(angles)))
    nodes = center+dirs*radius
    nodes[0], nodes[-1] = a, b
    handles = np.column_stack((-dirs[:, 1], dirs[:, 0]))*(4/3*math.tan(turn/(4*count))*radius)
    return list(np.stack((nodes[:-1], nodes[:-1]+handles[:-1], nodes[1:]-handles[1:], nodes[1:]), axis=1))


def source_controls(spec, tolerance):
    row = LIBRARY["outlines"][spec["source"]]
    scales = np.array([spec["length"]/row["length_m"], spec["width"]/row["width_m"]])
    if not np.isfinite(scales).all() or scales.min() <= 0:
        raise ValueError("灌丛的长度和宽度须为正数")
    angle = math.radians(spec.get("angle", 0))
    rotation = np.array([[math.cos(angle), math.sin(angle)], [-math.sin(angle), math.cos(angle)]])
    vertices = np.asarray(row["vertices_xyb_m"])
    curves = []
    for (x,y,bulge), end in zip(vertices, np.roll(vertices,-1,axis=0)):
        curves.extend(bulge_controls(np.array([x,y]), end[:2], bulge, tolerance/scales.max()))
    return (np.array(curves)*scales) @ rotation + spec["center"]


@dataclass
class Stroke:
    controls: np.ndarray
    steps: list
    points: np.ndarray
    surface: Polygon

    @property
    def outline(self):
        return self.surface.exterior

    @classmethod
    def build(cls, spec, tolerance):
        if not math.isfinite(tolerance) or tolerance<=0:
            raise ValueError("曲线离散误差须为正数")
        curves = source_controls(spec, tolerance*.1) if isinstance(spec,dict) else station_controls(spec)
        steps = [subdivisions(curve, tolerance) for curve in curves]
        points = np.vstack([value(curve,np.arange(n)[:,None]/n) for curve,n in zip(curves,steps)])
        surface = Polygon(points)
        if not surface.is_valid or not surface.area:
            raise ValueError("灌丛轮廓自交或退化，请调整该层控制点或带宽")
        return cls(curves,steps,points,surface)


def arc_samples(a,b,bulge,tolerance):
    chord=b-a
    length=np.linalg.norm(chord)
    if abs(bulge)*length/2 <= tolerance:
        return np.array([a,b])
    radius=length*(1+bulge**2)/(4*abs(bulge))
    center=(a+b)/2+np.array([-chord[1],chord[0]])*(1-bulge**2)/(4*bulge)
    angle=4*math.atan(bulge)
    start=math.atan2(a[1]-center[1],a[0]-center[0])
    step=2*math.acos(max(-1.,1-tolerance/radius))
    angles=start+np.linspace(0,angle,max(2,math.ceil(abs(angle)/step))+1)
    points=center+radius*np.column_stack((np.cos(angles),np.sin(angles)))
    points[0],points[-1]=a,b
    return points


def rings(geometry):
    return [r for p in polygons(geometry) for r in (p.exterior,*p.interiors)]


def polygonal(geometry):
    parts=list(polygons(geometry))
    return unary_union(parts) if parts else Polygon()


def circle_resolution(radius,tolerance):
    return max(12,math.ceil(math.pi/(4*math.acos(1-min(.5,tolerance/radius)))))


def concave_reliefs(geometry,radius,tolerance,wall_edges=None):
    """Keep the rounded return on plantable soil at a reentrant edge."""
    masks=[]
    for poly in polygons(geometry):
        for ring in rings(orient(poly,sign=1.)):
            coords=np.asarray(ring.simplify(tolerance*.04).coords[:-1])
            vectors=np.roll(coords,-1,axis=0)-coords
            unit=vectors/np.maximum(np.linalg.norm(vectors,axis=1)[:,None],1e-15)
            prev=np.roll(unit,1,axis=0)
            turn=np.arctan2(prev[:,0]*unit[:,1]-prev[:,1]*unit[:,0],(prev*unit).sum(axis=1))
            for i in np.flatnonzero(turn < -math.radians(12)):
                if wall_edges is not None and not wall_edges.is_empty and wall_edges.distance(Point(coords[i]))<=4*tolerance:
                    continue
                tangent=prev[i]+unit[i]
                length=np.linalg.norm(tangent)
                center=coords[i].copy()
                if length>=1e-9:
                    outside=np.array([tangent[1],-tangent[0]])/length
                    center+=outside*(radius*math.cos(turn[i]/2))
                masks.append(Point(center).buffer(radius,quad_segs=circle_resolution(radius,tolerance*.35)))
    return masks


def round_inside(geometry,radius,tolerance,wall_edges=None):
    if radius<=0 or geometry.is_empty:
        return geometry
    res=circle_resolution(radius,tolerance*.35)
    relieved=geometry
    for _ in range(3):
        masks=concave_reliefs(relieved,radius,tolerance,wall_edges)
        if masks:
            relieved=relieved.difference(unary_union(masks))
        inside=relieved.buffer(-(radius+tolerance*1.5),quad_segs=res)
        relieved=polygonal(inside.buffer(radius,quad_segs=res))
        if relieved.is_empty or not concave_reliefs(relieved,radius,tolerance,wall_edges):
            break
    return polygonal(relieved.simplify(tolerance*.65))


def viable_components(geometry,min_area,min_width):
    kept=[]
    for p in polygons(geometry):
        if p.area>=min_area and (not min_width or not p.buffer(-min_width/2,quad_segs=16).is_empty):
            kept.append(p)
    return polygonal(unary_union(kept))


def retain_wall_edges(raw,rounded,walls,domain,radius,tolerance):
    """Recover the surveyed wall run on the mother only. Grass-facing contacts keep their fillets."""
    eps=4*tolerance
    if raw.is_empty or rounded.is_empty or walls is None or walls.is_empty or raw.boundary.distance(walls)>eps:
        return rounded,[]
    merged=shapely.line_merge(walls)
    paths=[merged] if merged.geom_type=="LineString" else list(merged.geoms)
    corners=[]
    caps=[]
    rim_list=rings(raw)
    frontage=domain.boundary
    free_edge=raw.boundary.difference(frontage.buffer(2*eps))
    # Only vertices where the planting follows the existing construction on both sides
    # are hard corners. A free edge meeting the middle of a wall still rolls into it.
    for xy in {tuple(xy) for l in paths for xy in l.simplify(tolerance).coords}:
        point=Point(xy)
        rim=min(rim_list,key=lambda r:r.distance(point))
        if rim.distance(point)>eps:continue
        station=rim.project(point)
        reach=max(radius*.3,8*tolerance)
        p,q=[rim.interpolate((station+s*reach)%rim.length) for s in (-1,1)]
        if max(frontage.distance(p),frontage.distance(q))>eps:continue
        u=np.subtract(xy,p.coords[0]);v=np.subtract(q.coords[0],xy)
        angle=math.atan2(abs(u[0]*v[1]-u[1]*v[0]),u @ v)
        if angle<=math.radians(12):continue
        extent=radius*(2+math.tan(angle/2))
        if not free_edge.is_empty:
            extent=min(extent,point.distance(free_edge)*.77)
        if rounded.boundary.distance(point)>eps:
            caps.append(raw.intersection(point.buffer(max(extent,eps*2))))
        corners.append(xy)
    result=polygonal(unary_union([rounded,*caps]))

    def surveyed(rim):
        # The recovered cap meets the inset computation at sub-tolerance steps. Remove
        # those artificial steps before putting the surveyed wall vertices back.
        coords=np.asarray(rim.simplify(tolerance*2.4).coords).copy()
        indices=np.flatnonzero(shapely.distance(shapely.points(coords),walls)<=eps)
        for i in indices:
            nearby=next((p for p in corners if math.dist(coords[i],p)<eps),None)
            coords[i]=nearby if nearby is not None else nearest_points(Point(coords[i]),walls)[1].coords[0]
        result=[]
        indices=set(indices)
        for i,(a,b) in enumerate(zip(coords,coords[1:])):
            result.append(a)
            if i not in indices or i+1 not in indices or math.dist(a,b)<eps:continue
            pa,pb=Point(a),Point(b)
            path=next((l for l in paths if max(l.distance(pa),l.distance(pb))<tolerance*.03),None)
            if path is not None:
                run=substring(path,path.project(pa),path.project(pb))
                if run.length<math.dist(a,b)+4*eps:
                    result.extend(list(run.coords)[1:-1])
        return [*result,coords[-1]]

    fixed=[]
    for p in polygons(result):
        snapped=Polygon(surveyed(p.exterior),[surveyed(h) for h in p.interiors])
        fixed.append(shapely.make_valid(snapped))
    return polygonal(unary_union(fixed).intersection(raw)),corners


def tangent_bulge(start,end,direction):
    chord = end-start
    cross = direction[0]*chord[1]-direction[1]*chord[0]
    return math.tan(math.atan2(cross,direction @ chord)/2)


def biarc_segments(start,end,t0,t1):
    chord=end-start
    projection=chord @ (t0+t1)
    turn=max(0.,2*(1-t0 @ t1))
    length2=chord @ chord
    reach=length2/(projection+math.sqrt(projection**2+turn*length2))
    joint=(start+end+(t0-t1)*reach)/2
    return [(start,tangent_bulge(start,joint,t0)),(joint,-tangent_bulge(end,joint,-t1))]


def biarc_front(stations, tolerance):
    """A grass-facing chain of circular arcs through the shoulder, waist and return stations."""
    points = np.asarray(stations, dtype=float)
    if points.ndim != 2 or points.shape[1] != 2 or len(points) < 2 or not np.isfinite(points).all():
        raise ValueError("草坪侧弧线需要有效的二维控制点")
    chords = np.diff(points, axis=0)
    lengths = np.linalg.norm(chords, axis=1)
    if lengths.min() <= 1e-9:
        raise ValueError("草坪侧相邻控制点重合")
    unit = chords/lengths[:, None]
    tangents = np.vstack([unit[0], unit[:-1]+unit[1:], unit[-1]])
    norms = np.linalg.norm(tangents, axis=1)
    if norms.min() < 1e-7:
        raise ValueError("草坪侧弧线原路折返，请拉开两侧控制点")
    tangents /= norms[:, None]
    spans = []
    for start,end,t0,t1 in zip(points,points[1:],tangents,tangents[1:]):
        # Equal tangent distances give a stable G1 biarc, including the straight limit.
        (a,bulge),(joint,last)=biarc_segments(start,end,t0,t1)
        spans.extend([arc_samples(a,joint,bulge,tolerance)[:-1],arc_samples(joint,end,last,tolerance)[:-1]])
    return LineString(np.vstack([*spans, points[-1]]))


def frontage_outline(domain, spec, tolerance):
    """Close the grass-facing curve on the selected existing curb, retaining its vertices and corners."""
    picks = [Point(xy) for xy in spec["frontage"]]
    if len(picks) != 3 or any(p.is_empty for p in picks) or domain.is_empty:
        raise ValueError("贴边灌丛需要同一条边上的起点、途经点和终点")
    rim = min(rings(domain), key=lambda r:max(r.distance(p) for p in picks))
    snap = float(spec.get("snap", 4*tolerance))
    if not math.isfinite(snap) or snap < 0 or max(rim.distance(p) for p in picks) > snap:
        raise ValueError("贴边控制点超出同一条现状边的捕捉距离")
    start,via,end = [rim.project(p) for p in picks]
    forward = (end-start) % rim.length
    via_distance = (via-start) % rim.length
    if min(forward, rim.length-forward, via_distance, rim.length-via_distance,
           abs(forward-via_distance)) < tolerance:
        raise ValueError("贴边起点、途经点和终点应分开")
    reverse = via_distance > forward
    a,b = (end,start) if reverse else (start,end)
    if a < b:
        back = list(substring(rim,a,b).coords)
    else:
        back = list(substring(rim,a,rim.length).coords) + list(substring(rim,0,b).coords)[1:]
    if reverse:
        back.reverse()
    lawn = spec.get("lawn", {})
    if isinstance(lawn, dict) and "spaces" in lawn:
        from lawn_space import space_front
        gesture = biarc_front([back[0], *spec["free"], back[-1]], tolerance) if "free" in spec else None
        front = space_front(domain, back, gesture, lawn)
    else:
        front = biarc_front([back[0], *spec["free"], back[-1]], tolerance)
    if not domain.buffer(tolerance*.1).covers(front):
        raise ValueError("草坪侧回弧穿越了可种边界，请调整接脚或肩部")
    outline = Polygon([*front.coords, *back[-2:0:-1]])
    if not outline.is_valid or outline.area <= tolerance**2:
        raise ValueError("贴边母线自交或未围成有效种植面")
    return outline


def pin_path(path,points,epsilon):
    """Insert the exact end of each circular divider on the corresponding polygon segment."""
    coords=np.asarray(path.coords)
    lengths=np.linalg.norm(np.diff(coords,axis=0),axis=1)
    dist=np.r_[0.,np.cumsum(lengths)]
    insertions={}
    for xy in points:
        point=Point(xy)
        if path.distance(point)>epsilon:
            continue
        s=path.project(point)
        i=min(len(lengths)-1,max(0,int(np.searchsorted(dist,s,side="right")-1)))
        if min(abs(s-dist[i]),abs(s-dist[i+1]))>epsilon:
            insertions.setdefault(i,[]).append((s,xy))
    result=[]
    for i,xy in enumerate(coords[:-1]):
        result.append(tuple(xy))
        result.extend(p for _,p in sorted(insertions.get(i,[])))
    result.append(tuple(coords[-1]))
    return result


@dataclass
class Divider:
    band: int
    a: tuple
    b: tuple
    bulge: float
    line: LineString
    mark: int = 0
    between: tuple = ()


def make_divider(band_no,outer,inner,band,anchor,width,sag,lead,tolerance,used):
    if not outer or not inner:
        return None
    # Try the intended point first, then nearby positions if the island pinches or meets a hard corner.
    outer_ring=min(outer,key=lambda r:r.distance(anchor))
    station=outer_ring.project(anchor)
    for shift in (0.,.5,-.5,1.,-1.,2.,-2.):
        p=outer_ring.interpolate((station+shift*width)%outer_ring.length)
        if not band.buffer(tolerance*.1).covers(p):
            continue
        inner_ring=min(inner,key=lambda r:r.distance(p))
        base=inner_ring.project(p)
        for skew in (lead,0.):
            q=inner_ring.interpolate((base+skew*width)%inner_ring.length)
            a=np.asarray(p.coords[0]); b=np.asarray(q.coords[0]); chord=np.linalg.norm(b-a)
            if chord<width*.72 or chord>width*1.85:
                continue
            bulge=2*sag/chord
            points=arc_samples(a,b,bulge,tolerance*.25)
            trace=LineString(points)
            if (band.buffer(tolerance*.1).covers(trace) and
                    all(trace.distance(line)>width*.7 for line in used) and
                    all(band.contains(trace.interpolate(t,normalized=True)) for t in (.08,.3,.5,.7,.92))):
                return Divider(band_no,tuple(a),tuple(b),bulge,trace)
    return None


def split_band(band,dividers,tolerance):
    if not dividers:return list(polygons(band))
    pins=[pt for s in dividers for pt in (s.a,s.b)]
    outline=[LineString(pin_path(r,pins,tolerance*.001)) for r in rings(band)]
    net=unary_union([*outline,*[s.line for s in dividers]])
    parts=[p for p in polygonize(net) if band.covers(p.representative_point())]
    if unary_union(parts).symmetric_difference(band).area>max(tolerance**2,band.area*1e-9):
        raise ValueError("环带分块与原环带面积不闭合")
    return sorted(parts,key=lambda p:(p.centroid.x,p.centroid.y))


def adjoining_parts(joint,parts,width):
    center=np.array(joint.line.interpolate(.5,normalized=True).coords[0])
    v=np.subtract(joint.b,joint.a)
    normal=np.array([-v[1],v[0]])/np.linalg.norm(v)
    for fraction in (.03,.015,.06):
        side=[]
        for sign in (-1,1):
            probe=Point(center+sign*normal*width*fraction)
            side.append(next((j for j,p in enumerate(parts) if p.contains(probe)),None))
        if None not in side and side[0]!=side[1]:return tuple(side)
    return ()


def sector_indices(parts,joints):
    neighbours=[set() for _ in parts]
    for s in joints:
        a,b=s.between
        neighbours[a].add(b);neighbours[b].add(a)
    colors={}
    while len(colors)<len(parts):
        def used(i):return {colors[n] for n in neighbours[i] if n in colors}
        i=max((i for i in range(len(parts)) if i not in colors),key=lambda i:(len(used(i)),len(neighbours[i]),-i))
        blocked=used(i)
        colors[i]=next(k for k in range(len(blocked)+1) if k not in blocked)
    return [colors[i] for i in range(len(parts))]


def plantable_sectors(band,joints,width,min_area,tolerance):
    active=list(joints)
    omitted=[]
    while True:
        parts=split_band(band,active,tolerance)
        for s in active:
            s.between=adjoining_parts(s,parts,width)
        orphan=[s for s in active if not s.between]
        if orphan:
            omitted.extend((s.mark,"此处两侧属于同一品种面") for s in orphan)
            active=[s for s in active if s.between]
            continue
        small=sorted((i for i,p in enumerate(parts) if p.area<min_area),key=lambda i:parts[i].area)
        to_join=next(((i,[s for s in active if i in s.between]) for i in small
                      if any(i in s.between for s in active)),None)
        if to_join is None:
            return parts,active,omitted
        i,edges=to_join
        edge=max(edges,key=lambda s:parts[next(j for j in s.between if j!=i)].area)
        omitted.append((edge.mark,"小品种面并入相邻种植面"))
        active=[s for s in active if s is not edge]


def _synthesize_band_dividers(band_no, outer_rings, inner_rings, band, width, *,
                              spacing_m=None, count_override=None, sagitta_ratio=0.13,
                              lead=0.22, tolerance=0.003, palette_size=None, mark_start=0):
    """Auto-generate staggered circular divider arcs spanning only two adjacent rings."""
    if not outer_rings or not inner_rings or band.is_empty:
        return []
    synthesized = []
    mark = mark_start
    target_spacing = float(spacing_m) if spacing_m is not None else max(5.5, min(11.0, width * 6.5))
    for ring_idx, outer_ring in enumerate(outer_rings):
        ring_len = outer_ring.length
        if ring_len < max(2.2 * width, 3.0):
            continue
        if count_override is not None:
            if isinstance(count_override, (list, tuple)):
                n_cuts = int(count_override[min(band_no, len(count_override) - 1)])
            else:
                n_cuts = int(count_override)
        else:
            n_cuts = max(2, min(8, round(ring_len / target_spacing)))
        if n_cuts <= 0:
            continue
        if palette_size is not None and palette_size <= 2 and n_cuts % 2 == 1:
            n_cuts = max(2, n_cuts - 1) if n_cuts > 2 else 2
        phase = (0.09 + (band_no * 0.5 + ring_idx * 0.25) / max(1, n_cuts)) % 1.0
        for cut_idx in range(n_cuts):
            frac = (phase + cut_idx / n_cuts) % 1.0
            anchor = outer_ring.interpolate(frac, normalized=True)
            sign = 1.0 if (band_no + cut_idx) % 2 == 0 else -1.0
            sag = sign * width * sagitta_ratio
            joint = make_divider(
                band_no,
                [outer_ring],
                inner_rings,
                band,
                anchor,
                width,
                sag,
                lead,
                tolerance,
                [s.line for s in synthesized],
            )
            if joint is not None:
                joint.mark = mark
                mark += 1
                synthesized.append(joint)
    return synthesized


def _shape_mother(support, domain, outer, widths, radius, wall_edges, tolerance, view, options):
    frontage = isinstance(outer, dict) and "frontage" in outer
    controlled = isinstance(outer, dict) and "lawn" in outer
    explicit = controlled or any(options.values())
    legacy = not explicit and radius is not None and not frontage and not _native_source(outer)
    default = "auto" if frontage or not isinstance(outer, dict) or explicit else "preserve"
    if controlled and not options["outer_scene"] and options["outer_style"] in (None, "auto"):
        options["outer_style"] = "large_lawn"
    width = 2 * shapely.maximum_inscribed_circle(support, tolerance=.05).length if not support.is_empty else 0.
    profile = osc.resolve_outer_curve_config(
        options["outer_style"] or ("preserve" if legacy else default), scene=options["outer_scene"],
        width_m=width, outer_band_width_m=widths[0] if widths else None,
        end_style=options["outer_end_style"], curb_join=options["outer_curb_join"])
    info = dict(style=profile["style"], end_style=profile["end_style"], curb_join=profile["curb_join"],
                mode="preserve", issues=[], drift_m=0.)
    vertices, hard, corners = None, [], []
    single = view is None and support.geom_type == "Polygon" and not support.is_empty and not support.interiors
    lawn = frontage and profile["style"] in ("park", "large_lawn") and single
    if controlled and not lawn:
        raise ValueError("outer.lawn 需要单段贴边的 large_lawn 或 park 新设计，不能用于保形、裁片或孔洞")
    if lawn:
        profile["lawn"] = osc.lawn_controls(outer, profile, domain)
    if not legacy and profile["style"] != "preserve" and not profile.get("preserve_straight_geometry"):
        design = osc.design_polygon(support, domain, profile, tolerance, wall_edges) if single else None
        if not design and controlled:
            if profile["lawn"].get("spaces"):
                raise ValueError("空间控线无可行母线，请核对树组和留草范围、接脚、进深或是否需要断开贴边段")
            raise ValueError("草坪边没有满足贴边、范围与肩湾约束的解，请核对 free 顺序、肩湾方向或 hold_m")
        if not design and lawn:
            profile.pop("lawn")
            design = osc.design_polygon(support, domain, profile, tolerance, wall_edges)
        if design:
            candidate, vertices, hard = design
            corners = [point for line in hard for point in list(line.coords)[1:-1]]
            if not explicit and frontage and corners and (wall_edges is None or wall_edges.is_empty or
                    any(wall_edges.distance(Point(point)) > tolerance for point in corners)):
                legacy = True
                profile.pop("lawn", None)
                vertices, hard = None, []
            else:
                info.update(mode="designed" if any(vertex[2] for vertex in vertices) else "locked",
                            drift_m=round(candidate.exterior.hausdorff_distance(support.exterior), 4))
                support = candidate
        elif frontage and not explicit:
            legacy = True
        else:
            info["mode"] = "fallback"
            info["issues"].append("受净宽、边界、裁切或拓扑限制，保留原母线，请复核自由边")
    if legacy:
        info["mode"] = "legacy"
        if radius is None:
            radius = .65 * (min(widths) if widths else math.sqrt(support.area) * .075)
        support, corners = retain_wall_edges(support, round_inside(support, radius, tolerance, wall_edges),
                                             wall_edges, domain, radius, tolerance)
    elif not vertices and single:
        native = _native_source(outer)
        if native and domain.covers(Polygon(osc.sample_ring(native, min(.00025, tolerance * .15)))):
            vertices = native
        elif isinstance(outer, dict) and (outer.get("type") == "Polygon" or native):
            vertices = [(*point[:2], 0.) for point in orient(support).exterior.coords[:-1]]
            if native:
                info["issues"].append("源圆弧已被用地裁切，采用裁切后的计算边界")
    return support, vertices, hard, corners, profile, info


def build_group(domain,outer,widths,dividers=(),tolerance=.003,view=None,return_radii=None,
                outer_radius=None,min_component_area=None,min_component_width=None,wall_edges=None,
                divider_mode="manual",divider_spacing_m=None,dividers_per_band=None,
                divider_sagitta_ratio=.13,divider_lead=.22,prune_out_of_range_dividers=False,
                band_palette_sizes=None,outer_style=None,outer_scene=None,outer_end_style=None,outer_curb_join=None):
    """Draw one mother outline, cumulative inward offsets and circular species cuts across individual bands."""
    if not domain.is_valid or domain.geom_type not in ("Polygon","MultiPolygon"):
        raise ValueError("种植地须为有效面")
    widths=[float(w) for w in widths]
    if any(not math.isfinite(w) or w<=0 for w in widths):
        raise ValueError("每次向内偏移距离须为正数")
    if divider_mode not in DIVIDER_MODES:
        raise ValueError(f"divider_mode 须为 {DIVIDER_MODES} 之一")
    radii=[w*.7 for w in widths] if return_radii is None else list(map(float,return_radii))
    if len(radii)!=len(widths) or any(not math.isfinite(r) or r<0 for r in radii):
        raise ValueError("每圈回头半径应与带宽逐项对应，且为非负数")
    if not math.isfinite(tolerance) or tolerance<=0:
        raise ValueError("曲线离散误差须为正数")
    if isinstance(outer, dict) and "lawn" in outer:
        spatial = isinstance(outer["lawn"], dict) and "spaces" in outer["lawn"]
        if "frontage" not in outer or (not spatial and "free" not in outer) or {"source", "vertices_xyb_m"} & outer.keys():
            raise ValueError("草坪控线需要 frontage 和 free 或空间条件，不能重画定稿原弧")
    if not isinstance(outer, dict) and osc.parse_outer_style(outer_style or outer_scene) in ("formal_linear", "formal_block"):
        outer = {"type": "Polygon", "coordinates": [outer]}
    mother = _mother_geometry(domain, outer, tolerance)
    scale=min(widths) if widths else math.sqrt(mother.area)*.075
    outer_radius=None if outer_radius is None else float(outer_radius)
    min_area=3*scale**2 if min_component_area is None else float(min_component_area)
    min_width=1.2*scale if min_component_width is None else float(min_component_width)
    if any(not math.isfinite(v) or v<0 for v in (outer_radius or 0,min_area,min_width)):
        raise ValueError("母线圆角、最小独立面面积和可容纳宽度都应为非负数")
    shrub=polygonal(mother.intersection(domain))
    # A crop edge is a viewing limit. Extend only the design guide across it so offsets do not
    # acquire a straight border parallel to the screenshot. Every delivered part is still clipped.
    support=shrub if view is None else polygonal(shrub.union(mother.difference(view)))
    options = dict(outer_style=outer_style, outer_scene=outer_scene, outer_end_style=outer_end_style,
                   outer_curb_join=outer_curb_join)
    rounded, native, hard, wall_corners, profile, curve_info = _shape_mother(
        support, domain, outer, widths, outer_radius, wall_edges, tolerance, view, options)
    support=viable_components(rounded,min_area,min_width)
    if support.is_empty:
        if isinstance(outer, dict) and "lawn" in outer:
            raise ValueError("草坪控线组团未达到最小成片面积或可种宽度")
        native = None
        curve_info["issues"].append("未保留可种植的外圈")
    shrub=support if view is None else polygonal(support.intersection(view))
    offsets=[support]
    levels=[shrub]
    native_levels=[[native] if native else None]
    removed=[]
    for index,(width,radius) in enumerate(zip(widths,radii),1):
        if profile.get("preserve_straight_geometry") and return_radii is None:
            radius = 0.
        exact = []
        for parent, vertices in zip(polygons(offsets[-1]), native_levels[-1] or []):
            parts = osc.native_inset(vertices, width, radius, parent, tolerance)
            if parts is None:
                exact = []
                break
            exact.extend(parts)
        if exact:
            finished = polygonal(unary_union([part for part, _ in exact]))
        else:
            inset=polygonal(offsets[-1].buffer(-width,quad_segs=circle_resolution(width,tolerance)))
            finished=round_inside(inset,radius,tolerance)
        offset=viable_components(finished,min_area,min_width)
        if not finished.is_empty:
            removed.extend((index,p.area) for p in polygons(finished) if not offset.covers(p.representative_point()))
        if offset.is_empty:
            break
        offsets.append(offset)
        levels.append(offset if view is None else polygonal(offset.intersection(view)))
        native_levels.append([next(points for part, points in exact if part.covers(poly.representative_point()))
                              for poly in polygons(offset)] if exact else None)
    bands=[polygonal(a.difference(b)) for a,b in zip(levels,levels[1:])]
    joints=[]
    skipped=[]
    manual_bands_present = set()
    if divider_mode in ("manual", "hybrid"):
        for j,mark in enumerate(dividers):
            i=mark["band"]-1
            if not 0<=i<len(widths):
                if prune_out_of_range_dividers:
                    skipped.append((j,"层数调整后超出当前环带范围"))
                    continue
                raise ValueError("分种圆弧指定的环带不存在")
            manual_bands_present.add(i)
            if i+1>=len(levels) or not rings(levels[i+1]):
                skipped.append((j,"偏移后芯部已收尽"))
                continue
            if isinstance(mark["at"],(float,int)):
                root=max(polygons(shrub),key=lambda p:p.area).exterior
                anchor=root.interpolate(mark["at"]%1,normalized=True)
            else:
                anchor=Point(mark["at"])
            sag=mark.get("sagitta",widths[i]*.14)
            if not math.isfinite(sag) or not 0<abs(sag)<widths[i]/2:
                if prune_out_of_range_dividers:
                    sag = math.copysign(min(abs(sag), widths[i] * 0.42), sag or 1.0)
                else:
                    raise ValueError("短圆弧的有符号弓高绝对值须小于带宽的一半")
            joint=make_divider(i,rings(offsets[i]),rings(offsets[i+1]),bands[i],anchor,widths[i],sag,
                               mark.get("lead",.22),tolerance,[s.line for s in joints if s.band==i])
            if joint is not None:
                joint.mark=j
                joints.append(joint)
            else:skipped.append((j,"收尖、视框或保留面处无法横跨该带"))
    if divider_mode in ("auto", "hybrid"):
        next_mark = len(dividers)
        for i, band in enumerate(bands):
            if divider_mode == "hybrid" and i in manual_bands_present:
                continue
            if i + 1 >= len(levels) or not rings(levels[i + 1]):
                continue
            pal_size = None
            if band_palette_sizes is not None and i < len(band_palette_sizes):
                pal_size = band_palette_sizes[i]
            auto_joints = _synthesize_band_dividers(
                i,
                rings(offsets[i]),
                rings(offsets[i + 1]),
                band,
                widths[i],
                spacing_m=divider_spacing_m,
                count_override=dividers_per_band,
                sagitta_ratio=divider_sagitta_ratio,
                lead=divider_lead,
                tolerance=tolerance,
                palette_size=pal_size,
                mark_start=next_mark,
            )
            next_mark += len(auto_joints)
            joints.extend(auto_joints)
    parts=[]
    kept=[]
    for i,band in enumerate(bands):
        faces,edges,omitted=plantable_sectors(band,[s for s in joints if s.band==i],widths[i],min_area,tolerance)
        parts.append(faces)
        kept.extend(edges)
        skipped.extend(omitted)
    joints=sorted(kept,key=lambda s:s.mark)
    colors=[sector_indices(pp,[s for s in joints if s.band==i]) for i,pp in enumerate(parts)]
    return dict(shrub=shrub,levels=levels,bands=bands,core=levels[-1],dividers=joints,parts=parts,
                sector_indices=colors,skipped=sorted(skipped),removed=removed,wall_corners=wall_corners,
                native_levels=native_levels, outer_curve_audit=curve_info, profile=profile, walls=wall_edges,
                applied_widths_m=widths[:len(levels)-1], hard_edges=unary_union(hard), boundary=domain.boundary)


def arc_runs(points,tolerance):
    """Fit a line or a circular arc, splitting at excess deviation; the caller pins all T junctions."""
    pts=np.array(points,dtype=float)
    a,b=pts[0],pts[-1]
    if len(pts)==2:return [(a,0.)]
    local=pts-a
    chord=b-a
    length=np.linalg.norm(chord)
    if length>1e-12:
        distance=np.abs(local[:,0]*chord[1]-local[:,1]*chord[0])/length
        projection=local@chord/length
        if distance.max()<=tolerance*.65 and np.all(np.diff(projection)>=-tolerance*.05):
            return [(a,0.)]
        middle=int(np.abs(np.cumsum(np.r_[0.,np.linalg.norm(np.diff(pts,axis=0),axis=1)])-
                              LineString(pts).length/2).argmin())
        middle=min(len(pts)-2,max(1,middle))
        v=local[middle]
        cross=v[0]*chord[1]-v[1]*chord[0]
        if abs(cross)>length**2*1e-10:
            # Signed quarter sweep from the interior angle at an actual sample on the arc.
            angle=math.atan2(abs(cross),np.dot(-v,chord-v))
            bulge=math.copysign(math.tan((math.pi-angle)/2),cross)
            if abs(bulge)<1.5:
                trial=LineString(arc_samples(a,b,bulge,tolerance*.15))
                if shapely.hausdorff_distance(LineString(pts),trial,densify=.25)<tolerance*.8:
                    return [(a,bulge)]
    mid=len(pts)//2
    return arc_runs(pts[:mid+1],tolerance)+arc_runs(pts[mid:],tolerance)


def arc_vertices(line,pins,tolerance,*,hard_boundary=None):
    coords=np.asarray(pin_path(line,pins,tolerance*.001))
    fixed={0,len(coords)-1}
    if hard_boundary is not None:
        fixed.update(np.flatnonzero(shapely.distance(shapely.points(coords), hard_boundary) < 1e-8))
    for xy in pins:
        distances=np.linalg.norm(coords-xy,axis=1)
        if distances.min()<tolerance*.002: fixed.add(int(distances.argmin()))
    if line.is_ring:fixed.add((len(coords)-1)//2)
    # Preserve true hard-edge corners explicitly before fitting arcs.
    delta=np.diff(coords,axis=0)
    unit=delta/np.maximum(np.linalg.norm(delta,axis=1)[:,None],1e-15)
    fixed.update(int(i+1) for i in np.flatnonzero(np.sum(unit[:-1]*unit[1:],axis=1)<.95))
    stops=sorted(fixed)
    spans=[(pt,bl) for i,j in zip(stops,stops[1:]) for pt,bl in arc_runs(coords[i:j+1],tolerance)]
    if not line.is_ring:spans.append((coords[-1],0.))
    return [(pt[0],pt[1],bl) for pt,bl in spans]


def site_edge_paths(host, net, hard, controls, tolerance):
    outlines = [host.exterior, *host.interiors]
    paths = [arc_vertices(ring, [], tolerance, hard_boundary=hard) for ring in outlines]
    shell, *holes = [osc.sample_ring(path, .00001) for path in paths]
    fitted = Polygon(shell, holes)
    if (fitted.is_valid and net.buffer(1e-8).covers(fitted) and
            (controls.is_empty or fitted.symmetric_difference(host).intersection(controls).area < 1e-8)):
        return paths
    return [[(*point[:2], 0.) for point in ring.coords[:-1]] for ring in outlines]


def smooth_ring_vertices(ring,pins,tolerance,wall_corners=(),wall_edges=None):
    """Match the tangent at every CAD join, keeping divider endpoints as exact editable vertices."""
    corners=[p for p in wall_corners if ring.distance(Point(p))<tolerance*.25]
    base=np.array(arc_vertices(ring,[*pins,*corners],tolerance*.4))
    # A polygon overlay may leave coincident vertices at machine precision. Their chord
    # has no reliable bearing after transfer to large survey coordinates.
    protected=[np.asarray(p) for p in [*pins,*corners]]
    while True:
        lengths=np.linalg.norm(np.roll(base[:,:2],-1,axis=0)-base[:,:2],axis=1)
        short=np.flatnonzero(lengths<tolerance*.001)
        if not len(short):break
        i=int(short[0]);j=(i+1)%len(base)
        if any(np.linalg.norm(p-base[i,:2])<tolerance*.00001 for p in protected):
            base[j,:2]=base[i,:2]
        base=np.delete(base,i,axis=0)
    xy=base[:,:2]
    chord=np.roll(xy,-1,axis=0)-xy
    heading=np.arctan2(chord[:,1],chord[:,0])
    sweep=2*np.arctan(base[:,2])
    incoming=np.roll(heading+sweep,1)
    difference=np.angle(np.exp(1j*((heading-sweep)-incoming)))
    tangent_angle=incoming+difference/2
    start_angle=tangent_angle.copy()
    end_angle=np.roll(tangent_angle,-1)
    fixed=np.zeros(len(xy),dtype=bool)
    wall_runs={}
    if wall_edges is not None and not wall_edges.is_empty:
        # A straight shared wall is exported as the original segment, including its bearings.
        sample=(xy+np.roll(xy,-1,axis=0))/2
        on_wall=shapely.distance(shapely.points(xy),wall_edges)<tolerance*1.5
        sagitta=np.linalg.norm(chord,axis=1)*np.abs(base[:,2])/2
        fixed=(on_wall & np.roll(on_wall,-1) & (sagitta<tolerance*.6) &
               (shapely.distance(shapely.points(sample),wall_edges)<tolerance*4))
        merged=shapely.line_merge(wall_edges)
        paths=[merged] if merged.geom_type=="LineString" else list(merged.geoms)
        for i in np.flatnonzero(fixed):
            previous=(i-1)%len(xy);following=(i+1)%len(xy)
            end_angle[previous]=heading[i]
            start_angle[following]=heading[i]
            a,b=Point(xy[i]),Point(xy[following])
            path=next((l for l in paths if max(l.distance(a),l.distance(b))<tolerance*.06),None)
            if path is not None:
                portion=substring(path,path.project(a),path.project(b))
                if portion.length<=np.linalg.norm(chord[i])+tolerance*14:
                    middle=[np.asarray(p) for p in list(portion.coords)[1:-1]
                            if min(a.distance(Point(p)),b.distance(Point(p)))>tolerance*.0001]
                    if middle:
                        wall_runs[i]=middle
                        v=middle[0]-xy[i];w=xy[following]-middle[-1]
                        end_angle[previous]=math.atan2(v[1],v[0])
                        start_angle[following]=math.atan2(w[1],w[0])
    for pt in corners:
        i=int(np.argmin(np.linalg.norm(xy-pt,axis=1)))
        start_angle[i]=heading[i]-sweep[i]
        end_angle[i-1]=incoming[i]
    starts=np.column_stack([np.cos(start_angle),np.sin(start_angle)])
    ends=np.column_stack([np.cos(end_angle),np.sin(end_angle)])

    def fit(a,b,bulge,t0,t1):
        pair=biarc_segments(a,b,t0,t1)
        (start,first),(middle,last)=pair
        # The distance between circular arcs with the same ends is bounded by their
        # midspan sag difference. Verify the composed candidate against the source arc.
        original=LineString(arc_samples(a,b,bulge,tolerance*.1))
        candidate=LineString(np.vstack([arc_samples(start,middle,first,tolerance*.1)[:-1],
                                         arc_samples(middle,b,last,tolerance*.1)]))
        if original.hausdorff_distance(candidate)<=tolerance*.45:
            return pair
        v=b-a
        mid=(a+b)/2+np.array([v[1],-v[0]])*(bulge/2)
        tangent=v/np.linalg.norm(v)
        half=math.tan(math.atan(bulge)/2)
        return fit(a,mid,half,t0,tangent)+fit(mid,b,half,tangent,t1)

    result=[]
    for i,(a,b,bulge,t0,t1) in enumerate(zip(xy,np.roll(xy,-1,axis=0),base[:,2],starts,ends)):
        if fixed[i]:
            result.append((float(a[0]),float(a[1]),0.))
            result.extend((float(v[0]),float(v[1]),0.) for v in wall_runs.get(i,[]))
            continue
        result.extend((float(pt[0]),float(pt[1]),float(v) if abs(v)>1e-9 else 0.)
                      for pt,v in fit(a,b,bulge,t0,t1))
    return result


def cad_linework(group, arc_tol, adaptive=False):
    """Keep the design arcs intact, adding only shared vertices for the kept species cuts."""
    info = group["outer_curve_audit"]
    profile = group["profile"]
    levels, snapped = [], {}
    for depth, (level, native) in enumerate(zip(group["levels"], group["native_levels"])):
        pins = [cut.a for cut in group["dividers"] if cut.band == depth]
        pins += [cut.b for cut in group["dividers"] if cut.band + 1 == depth]
        if native:
            paths = []
            for ring, design in zip(rings(level), native):
                local = [pin for pin in pins if ring.distance(Point(pin)) < 1e-7]
                vertices, projected = osc.split_at_pins(design, local, .00026)
                snapped.update(projected)
                paths.append(vertices)
        elif depth == 0 and (info["mode"] == "fallback" or profile.get("preserve_straight_geometry")):
            paths = [[(*point[:2], 0.) for point in pin_path(ring, pins, 1e-7)[:-1]] for ring in rings(level)]
        elif depth == 0 and (adaptive or info["mode"] != "legacy"):
            paths = [arc_vertices(ring, pins, arc_tol) for ring in rings(level)]
        else:
            paths = [smooth_ring_vertices(ring, pins, arc_tol, group["wall_corners"] if not depth else (),
                                          group["walls"] if not depth else None) for ring in rings(level)]
        levels.append(paths)
    joints = [(snapped.get(cut.a, cut.a), snapped.get(cut.b, cut.b), cut.bulge) for cut in group["dividers"]]
    info.update(cad_vertex_count=sum(map(len, levels[0])),
                cad_arc_count=sum(1 for path in levels[0] for vertex in path if abs(vertex[2]) > 1e-9),
                native_offset_count=sum(bool(native) for native in group["native_levels"][1:]),
                max_pin_adjustment_mm=round(max((math.dist(pin, snap) * 1000 for pin, snap in snapped.items()), default=0.), 4))
    if len(levels[0]) == 1:
        design = (group["native_levels"][0] or levels[0])[0]
        info.update(osc.audit_outer_ring_vertices(design, domain_boundary=group["boundary"],
                    hard_edges=group["hard_edges"], profile=profile))
        if info["mode"] == "designed":
            info["issues"].extend(osc.design_issues(info, profile))
    info["status"] = "review" if info["issues"] else "ok"
    return levels, joints


def outer_curve_summary(records):
    audits = [record["outer_curve_audit"] for record in records if "outer_curve_audit" in record]
    return dict(group_count=len(audits), designed_count=sum(item["mode"] == "designed" for item in audits),
                review_count=sum(item["status"] == "review" for item in audits),
                cad_arc_count=sum(item["cad_arc_count"] for item in audits),
                uniform_wave_count=sum(bool(item.get("uniform_wave_warning")) for item in audits))


def add_divider(model,layer,a,b,bulge):
    from ezdxf.math import bulge_to_arc
    center,start,end,radius=bulge_to_arc(a,b,bulge)
    return model.add_arc(center,radius,math.degrees(start),math.degrees(end),dxfattribs={"layer":layer})


def write_project(brief,dest,*,base_dir=None,shrub_balls_override=None,shrub_linework_overrides=None):
    if ("groups" in brief) == ("sites" in brief):
        raise ValueError("提供已定稿 groups 或按场地设计的 sites")
    adaptive = "sites" in brief
    if adaptive:
        from planting_constraints import draw_analysis, read_constraints
        from shrub_sites import finish_sites, plant_face, read_areas, site_groups, stock_table
    elif "stock" in brief:
        from shrub_sites import plant_face, read_areas, stock_table
    elif "cad" in brief:
        from shrub_sites import read_areas
    if "lawn_axis" in brief and (adaptive or not brief["groups"]):
        raise ValueError("lawn_axis 用于包含原生母线的 groups 简报")
    directory = Path(base_dir or ".")
    if "cad" in brief and (directory/brief["cad"]).resolve() == Path(dest).resolve():
        raise ValueError("源 CAD 和输出 DXF 应使用独立文件")
    if "residential" in brief:
        if not adaptive:
            raise ValueError("住宅全场配植需要 sites 分区")
        if any(site.get("spaces") for site in brief["sites"]):
            raise ValueError("住宅空间控线请在 shrub_groups 的 outer.lawn.spaces 登记，不可直接使用 sites[].spaces")
        from residential_planting import write_residential
        return write_residential(
            brief,
            dest,
            directory,
            shrub_balls_override=shrub_balls_override,
            shrub_linework_overrides=shrub_linework_overrides,
        )
    if "cad" in brief or adaptive or "stock" in brief:
        read_area, parcel, domain = read_areas(brief, directory)
    else:
        parcel = shape(brief["plantable"])
        if parcel.geom_type not in ("Polygon", "MultiPolygon") or parcel.is_empty or not parcel.is_valid:
            raise ValueError("plantable 应为有效 GeoJSON Polygon 或 MultiPolygon")
        masks = [shape(mask) for mask in brief.get("protected", [])]
        if any(mask.geom_type not in ("Polygon", "MultiPolygon") or mask.is_empty or not mask.is_valid for mask in masks):
            raise ValueError("protected 应由有效 GeoJSON Polygon 或 MultiPolygon 组成")
        domain = parcel.difference(unary_union(masks)) if masks else parcel
        read_area = None
    tolerance=float(brief.get("tolerance_m",.003))
    arc_tol=float(brief.get("arc_tolerance_m",.003))
    if any(not math.isfinite(t) or t <= 0 for t in (tolerance, arc_tol)):
        raise ValueError("几何与圆弧误差须为正数")
    stock = stock_table(brief) if adaptive or "stock" in brief else None
    if adaptive:
        domain, controls = read_constraints(brief, read_area, domain)
        groups, summary, site_bounds, remainder = site_groups(brief, read_area, parcel, domain, stock, tolerance, controls[1])
    else:
        if any(brief.get(k) for k in ("circulation", "sightlines", "trees")):
            raise ValueError("登记流线、视域和乔木联查时使用 sites 分区入口")
        groups = brief["groups"]
    drawing=ezdxf.new("R2013");drawing.units=6
    drawing.appids.new("SHRUB_SPECIES")
    model=drawing.modelspace()
    def layer(name,color,hidden=False):
        if name not in drawing.layers:
            table=drawing.layers.new(name,dxfattribs={"color":color})
            if hidden:table.off()
        return name
    for ring in rings(domain):
        model.add_lwpolyline(list(ring.coords)[:-1],close=True,dxfattribs={"layer":layer("SITE",7)})

    site_beds = []

    def fill(part, label, name, color, record, view_id):
        e = model.add_hatch(dxfattribs={"layer":layer(name, color, not adaptive)})
        e.set_solid_fill(color=256, style=0)
        e.dxf.color = color
        e.set_xdata("SHRUB_SPECIES", [(1000, label)])
        for n, ring in enumerate((part.exterior, *part.interiors)):
            e.paths.add_polyline_path(list(ring.coords)[:-1], is_closed=True, flags=1 if n == 0 else 0)
        if stock is not None:
            if label not in stock:
                raise ValueError(f"{record['id']} 的分种面缺少已核排布规格：{label}")
            if adaptive:
                e.dxf.true_color = int(stock[label]["color"], 16)
            face = plant_face(model, e, part, label, stock[label], record["id"])
            if adaptive:
                face.update(height_m=stock[label]["height_m"], view=view_id)
                site_beds.append((record["id"], label, part, stock[label]["height_m"]))
            record["faces"].append(face)
        return e

    occupied=Polygon()
    reports=[]
    built_entries=[]
    edge_domains = {}
    if adaptive:
        low = [geom.boundary for item, geom in controls[1] if item["mode"] == "low"]
        for site, record in zip(brief["sites"], summary["sites"]):
            if "lawn_space" not in record:
                continue
            net = site_bounds[site["id"]].intersection(domain)
            masks = [shape(space["geometry"]) for space in site.get("spaces", [])]
            edge_domains[site["id"]] = net, unary_union([net.boundary, *low]), unary_union(masks)
    for index, spec in enumerate(groups, 1):
        record = spec["site"] if adaptive else dict(id=spec.get("id", f"G{index}"), faces=[])
        if adaptive and "faces" in spec:
            if record["method"] == "edge":
                paths = site_edge_paths(spec["host"], *edge_domains[record["id"]], min(arc_tol, tolerance))
            else:
                paths = [arc_vertices(ring, [], arc_tol) for ring in rings(spec["host"])]
            for vertices in paths:
                model.add_lwpolyline(vertices, format="xyb", close=True,
                                     dxfattribs={"layer":layer("SHRUB-EDGE", 3)})
            for knots in spec["seams"]:
                points, vector = spline_data(knots, False)
                seam = model.add_spline(degree=3, dxfattribs={"layer":layer("SHRUB-SEAM", 84)})
                seam.control_points = [(x, y, 0) for x, y in points]
                seam.knots = vector
            for label, part in spec["faces"]:
                fill(part, label, "FILL-DRIFT", 101, record, spec["view_id"])
            continue
        if "lawn_axis" in brief and isinstance(spec["outer"], dict):
            lawn = spec["outer"].get("lawn")
            if isinstance(lawn, dict) and isinstance(lawn.get("spaces"), list) and lawn["spaces"]:
                spaces = [*lawn["spaces"], osc.axis_space(brief["lawn_axis"])]
                spec = dict(spec, outer=dict(spec["outer"], lawn=dict(lawn, spaces=spaces)))
        walls=unary_union([shape(s) for s in spec.get("wall_edges",brief.get("wall_edges",[]))])
        if not walls.is_empty and walls.geom_type not in ("LineString","MultiLineString"):
            raise ValueError("贴墙段应为源图对应的 LineString 或 MultiLineString")
        resolved_lw = resolve_shrub_linework_spec(
            domain, spec, brief=brief, overrides=shrub_linework_overrides, tolerance=tolerance, group_id=record["id"]
        )
        palette_spec = spec.get("species", [])
        band_defaults = (brief.get("shrub_linework") or {}).get("band_species_defaults", [])
        band_palette_sizes = []
        for band_idx in range(len(resolved_lw["widths_m"])):
            if band_idx < len(palette_spec) and palette_spec[band_idx]:
                band_palette_sizes.append(len(palette_spec[band_idx]))
            elif band_idx < len(band_defaults) and band_defaults[band_idx]:
                band_palette_sizes.append(len(band_defaults[band_idx]))
            else:
                band_palette_sizes.append(None)
        g=build_group(spec["host"] if adaptive else domain,spec["outer"],resolved_lw["widths_m"],spec.get("dividers",[]),tolerance,
                      return_radii=resolved_lw["return_radii_m"],outer_radius=resolved_lw["outer_radius_m"],
                      min_component_area=resolved_lw["min_component_area_m2"],
                      min_component_width=resolved_lw["min_component_width_m"],wall_edges=walls,
                      divider_mode=resolved_lw["divider_mode"],
                      divider_spacing_m=resolved_lw["divider_spacing_m"],
                      dividers_per_band=resolved_lw["dividers_per_band"],
                      divider_sagitta_ratio=resolved_lw["divider_sagitta_ratio"],
                      divider_lead=resolved_lw["divider_lead"],
                      prune_out_of_range_dividers=resolved_lw["adjusted"],
                      band_palette_sizes=band_palette_sizes, **resolved_lw["outer_options"])
        if g["shrub"].intersection(occupied).area>1e-7:raise ValueError("两个外圈有面积重叠")
        occupied=occupied.union(g["shrub"])
        cad_levels, cad_joints = cad_linework(g, arc_tol, adaptive)
        for i,paths in enumerate(cad_levels):
            name=layer("SHRUB-EDGE" if i==0 else f"SHRUB-OFFSET-{i}",3 if i==0 else 92)
            for vertices in paths:
                model.add_lwpolyline(vertices,format="xyb",close=True,dxfattribs={"layer":name})
        for joint in cad_joints:add_divider(model,layer("SHRUB-DIVIDER",84),*joint)
        group_faces = []
        for i,parts in enumerate([*g["parts"],list(polygons(g["core"]))]):
            for j,p in enumerate(parts):
                name="FILL-CORE" if i==len(g["parts"]) else f"FILL-BAND-{i+1}"
                color=101-(i%3)*8
                layer(name,color,not adaptive)
                if i<len(g["parts"]):
                    number=g["sector_indices"][i][j]
                    palette=spec.get("species",[])
                    if i < len(palette) and palette[i]:
                        band_palette = palette[i]
                    elif i < len(band_defaults) and band_defaults[i]:
                        band_palette = band_defaults[i]
                    elif resolved_lw["adjusted"] and palette:
                        base_pal = list(palette[-1])
                        shift = i % len(base_pal)
                        band_palette = base_pal[shift:] + base_pal[:shift]
                    else:
                        band_palette = None
                    if band_palette is not None:
                        if number >= len(band_palette):
                            if resolved_lw["adjusted"]:
                                extra_pool = [sp for row in [*palette, *band_defaults] for sp in row if sp not in band_palette]
                                extended = [*band_palette, *extra_pool]
                                label = extended[number] if number < len(extended) else f"环带{i+1}-品种{number+1}"
                            else:
                                raise ValueError(f"环带 {i+1} 的相邻分块需要更多品种")
                        else:
                            label = band_palette[number]
                    else:
                        label = f"环带{i+1}-品种{number+1}"
                    color+=number%3
                else:label=spec.get("core_species","芯部")
                e = fill(p, label, name, color, record, spec.get("view_id"))
                group_faces.append((label, p))
                if not adaptive and i==len(g["parts"]):
                    e.dxf.color=256
        line_info = dict(dividers=len(g["dividers"]),band_parts=list(map(len,g["parts"])),skipped=g["skipped"],
                         actual_offsets=len(g["levels"])-1,actual_layers=len(g["levels"]),
                         requested_layers=resolved_lw["requested_layers"],
                         applied_widths_m=g["applied_widths_m"],divider_mode=resolved_lw["divider_mode"],
                         outer_curve_audit=g["outer_curve_audit"],
                         merged_components=g["removed"])
        if adaptive:
            record.setdefault("rings", []).append(line_info)
        else:
            line_info["id"] = record["id"]
            if stock is not None:
                line_info.update(record)
            g["walls"] = walls
            built_entries.append(dict(id=record["id"], group=g, spec=spec, faces=group_faces))
            reports.append(line_info)
    for entry in built_entries:
        spaces = entry["group"]["profile"].get("lawn", {}).get("spaces", [])
        for name, role, patch in spaces:
            if role == "lawn" and occupied.intersection(patch).area > 1e-8:
                raise ValueError(f"其他组团侵入 {entry['id']} 指定的留草面：{name}")
    if "lawn_axis" in brief:
        opening = osc.audit_lawn_axis(brief["lawn_axis"], domain, [entry["group"] for entry in built_entries])
        for report in reports:
            report["lawn_axis"] = opening
    canopy_report = None
    if not adaptive and "canopy" in brief:
        from layered_canopy import place_layered_canopy_on_groups
        canopy_report = place_layered_canopy_on_groups(
            drawing, built_entries, brief, domain, shrub_balls_override=shrub_balls_override
        )
    if adaptive:
        summary["analysis"] = draw_analysis(drawing, controls, site_beds, site_bounds)
        for site in summary["sites"]:
            handles = []
            for r in rings(site_bounds[site["id"]]):
                e = model.add_lwpolyline(list(r.coords)[:-1], close=True, dxfattribs={"layer":layer("SITE-ZONES", 8, True)})
                e.set_xdata("PLANT_ANALYSIS", [(1000,site["id"])])
                handles.append(e.dxf.handle)
            site["boundary_handles"] = handles
        for r in rings(remainder):
            model.add_lwpolyline(list(r.coords)[:-1], close=True, dxfattribs={"layer":layer("SITE-UNASSIGNED", 1)})
        finish_sites(summary, "project" if "stock" in brief else "scheme", stock)
        summary["outer_curve_summary"] = outer_curve_summary(row for site in summary["sites"] for row in site.get("rings", []))
        model.set_redraw_order((e.dxf.handle, "1") for e in model.query("HATCH"))
    if not domain.is_empty:
        a,b,c,d=domain.bounds
        drawing.set_modelspace_vport(height=max(d-b,c-a)*1.12,center=((a+c)/2,(b+d)/2))
    dest = Path(dest)
    with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".dxf", delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        drawing.saveas(temp_path)
        os.replace(temp_path, dest)
    finally:
        temp_path.unlink(missing_ok=True)
    if canopy_report is not None:
        linework_summary = {
            "group_count": len(reports),
            "outer_curve_summary": outer_curve_summary(reports),
            "total_outer_rings": sum(len(rings(e["group"]["levels"][0])) for e in built_entries),
            "total_inset_rings": sum(
                sum(len(rings(lvl)) for lvl in e["group"]["levels"][1:]) for e in built_entries
            ),
            "total_dividers": sum(r["dividers"] for r in reports),
            "group_layers": {r["id"]: r["actual_layers"] for r in reports},
            "group_widths_m": {r["id"]: r["applied_widths_m"] for r in reports},
        }
        return dict(
            groups=reports,
            shrub_linework_summary=linework_summary,
            canopy=canopy_report,
            include_shrub_balls=canopy_report["include_shrub_balls"],
            transition_mode=canopy_report["transition_mode"],
            tier_summary=canopy_report["tier_summary"],
            omitted_balls=canopy_report["omitted_balls"],
            status="review" if linework_summary["outer_curve_summary"]["review_count"] else canopy_report["status"],
        )
    return summary if adaptive else reports


def write_with_report(brief, dest, report, base_dir, *, shrub_balls_override=None, shrub_linework_overrides=None):
    """Stage both files before publishing. Restore the previous schedule if the CAD is locked."""
    protected = {(Path(base_dir)/brief["cad"]).resolve()} if "cad" in brief else set()
    if dest.resolve() == report.resolve() or protected.intersection((dest.resolve(), report.resolve())):
        raise ValueError("源 CAD、输出 DXF 和清单应使用独立文件")
    with tempfile.TemporaryDirectory(dir=dest.parent) as cad_dir, tempfile.TemporaryDirectory(dir=report.parent) as json_dir:
        staged_cad = Path(cad_dir)/"plan.dxf"
        staged_report = Path(json_dir)/"schedule.json"
        result = write_project(
            brief,
            staged_cad,
            base_dir=base_dir,
            shrub_balls_override=shrub_balls_override,
            shrub_linework_overrides=shrub_linework_overrides,
        )
        staged_report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        previous = Path(json_dir)/"previous.json"
        if report.exists():
            shutil.copyfile(report, previous)
        os.replace(staged_report, report)
        try:
            os.replace(staged_cad, dest)
        except OSError:
            if previous.exists():
                os.replace(previous, report)
            else:
                report.unlink()
            raise


def build_linework_overrides_from_args(args):
    overrides = {}
    for key, parse in OUTER_OPTIONS.items():
        if getattr(args, key, None) is not None:
            overrides[key] = parse(getattr(args, key))
    if getattr(args, "shrub_layers", None) is not None:
        overrides["shrub_layers"] = parse_shrub_layers_option(args.shrub_layers)
    if getattr(args, "shrub_widths", None) is not None:
        overrides["widths_m"] = parse_shrub_widths_option(args.shrub_widths)
    if getattr(args, "band_scale", None) is not None:
        overrides["band_scale"] = float(args.band_scale)
    if getattr(args, "auto_dividers", None) is not None:
        overrides["auto_dividers"] = bool(args.auto_dividers)
    if getattr(args, "divider_mode", None) is not None:
        overrides["divider_mode"] = str(args.divider_mode).strip()
    if getattr(args, "divider_spacing", None) is not None:
        overrides["divider_spacing_m"] = float(args.divider_spacing)
    if getattr(args, "divider_sagitta_ratio", None) is not None:
        overrides["divider_sagitta_ratio"] = float(args.divider_sagitta_ratio)
    if getattr(args, "outer_radius", None) is not None:
        overrides["outer_radius_m"] = float(args.outer_radius)
    if getattr(args, "min_component_area", None) is not None:
        overrides["min_component_area_m2"] = float(args.min_component_area)
    if getattr(args, "min_component_width", None) is not None:
        overrides["min_component_width_m"] = float(args.min_component_width)
    group_overrides = {}
    raw_group_ov = getattr(args, "group_overrides", None)
    if isinstance(raw_group_ov, dict):
        for gid, cfg in raw_group_ov.items():
            if isinstance(cfg, dict):
                group_overrides[str(gid).strip()] = dict(cfg)
    if getattr(args, "group_layers", None) is not None:
        for gid, layers_val in parse_group_layers_option(args.group_layers).items():
            group_overrides.setdefault(gid, {})["shrub_layers"] = layers_val
    if getattr(args, "group_widths", None) is not None:
        for gid, widths_val in parse_group_widths_option(args.group_widths).items():
            group_overrides.setdefault(gid, {})["widths_m"] = widths_val
    if group_overrides:
        overrides["group_overrides"] = group_overrides
    return overrides or None


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brief",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--report", type=Path, help="把分区、分面与苗木用量写入 UTF-8 JSON")
    parser.add_argument(
        "--shrub-balls",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="显式开启（--shrub-balls）或关闭（--no-shrub-balls）灌木球配置，覆盖简报内的 include_shrub_balls",
    )
    parser.add_argument(
        "--shrub-layers",
        default=None,
        help="自由调整灌木线总层数（含芯部），如 1/2/3/4 或 auto（按地块可种宽度自动匹配）",
    )
    parser.add_argument(
        "--shrub-widths",
        default=None,
        help="自由指定从外到内逐层带宽（米），逗号分隔，如 1.25,0.95,0.85",
    )
    parser.add_argument(
        "--band-scale",
        type=float,
        default=None,
        help="按比例整体缩放灌木带宽（>0，如 0.85 收紧、1.15 加宽）",
    )
    parser.add_argument(
        "--group-layers",
        default=None,
        help="按组团自由调整灌木层数，如 G1=4,G2=3,G3=2（支持 auto）",
    )
    parser.add_argument(
        "--group-widths",
        default=None,
        help="按组团自由指定逐层带宽（米），如 G1=1.10/0.95/0.80;G2=1.30/1.00;G3=1.05",
    )
    parser.add_argument(
        "--auto-dividers",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="开启（--auto-dividers）或关闭（--no-auto-dividers）跨层错位短圆弧自动分种",
    )
    parser.add_argument(
        "--divider-mode",
        choices=DIVIDER_MODES,
        default=None,
        help="短圆弧分种模式：manual（仅手动）/ auto（全自动错位）/ hybrid（已有手动+新增层自动）",
    )
    parser.add_argument(
        "--divider-spacing",
        type=float,
        default=None,
        help="自动分种短圆弧间距（米，默认按带宽自动计算）",
    )
    parser.add_argument(
        "--divider-sagitta-ratio",
        type=float,
        default=None,
        help="自动分种短圆弧弓高与带宽比值，默认 0.13（须小于 0.48）",
    )
    parser.add_argument("--outer-radius", type=float, default=None, help="自由外缘倒圆半径（米）")
    parser.add_argument("--outer-style", help="外圈手法：" + ", ".join(osc.OUTER_STYLES))
    parser.add_argument("--outer-end-style", help="端部收头：auto / return / tangent / preserve")
    parser.add_argument("--outer-curb-join", help="贴边交接：auto / crisp / smooth")
    parser.add_argument("--min-component-area", type=float, default=None, help="内偏独立闭圈最小保留面积（m²）")
    parser.add_argument("--min-component-width", type=float, default=None, help="内偏独立闭圈最小可容纳直径（米）")
    args=parser.parse_args()
    brief = json.loads(args.brief.read_text("utf-8-sig"))
    inputs = {args.brief.resolve()}
    if "cad" in brief:
        inputs.add((args.brief.parent / brief["cad"]).resolve())
    if args.output.resolve() in inputs or (args.report and args.report.resolve() in inputs | {args.output.resolve()}):
        parser.error("简报、源 CAD、输出 DXF 和清单应使用独立文件")
    linework_overrides = build_linework_overrides_from_args(args)
    if args.report:
        write_with_report(
            brief,
            args.output,
            args.report,
            args.brief.parent,
            shrub_balls_override=args.shrub_balls,
            shrub_linework_overrides=linework_overrides,
        )
    else:
        result = write_project(
            brief,
            args.output,
            base_dir=args.brief.parent,
            shrub_balls_override=args.shrub_balls,
            shrub_linework_overrides=linework_overrides,
        )
        print(json.dumps(result,ensure_ascii=False))



"""Render publication-grade layered shrub linework & high/mid/low canopy sheets directly from DXF."""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import ezdxf
from ezdxf.path import make_path
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import Point, Polygon, box, shape
from shapely.ops import unary_union

PAPER = "#faf9f5"
CANVAS_BG = "#f5f5ef"
INK = "#234334"
TEXT = "#536859"
RULE = "#beccbf"
LAWN_LINEWORK = "#f2f4ec"
LAWN_OVERLAY = "#e7eddd"
ROAD_FILL = "#ddd9cf"
ENTRY_FILL = "#e7dfce"
HARD_STROKE = "#777d70"

EDGE_COLOR = "#2c503d"
INSET_COLOR = "#5b7864"
ARC_LINEWORK = "#ac4f26"
ARC_OVERLAY = "#92603b"

SPECIES_PALETTE = {
    "南天竹": (138, 161, 141),
    "阔叶十大功劳": (132, 156, 136),
    "八角金盘": (146, 168, 144),
    "海桐": (166, 187, 152),
    "茶梅": (184, 198, 156),
    "金叶女贞": (212, 197, 148),
    "金森女贞": (210, 196, 146),
    "红叶石楠": (205, 174, 156),
    "花叶良姜": (176, 196, 156),
    "小叶栀子": (196, 209, 172),
    "杜鹃": (219, 188, 168),
    "毛鹃": (217, 186, 166),
    "阔叶麦冬": (182, 200, 165),
    "麦冬": (186, 203, 168),
    "草坪": (231, 237, 221),
    "果岭草": (231, 237, 221),
    "马尼拉草坪": (231, 237, 221),
}

BAND_FALLBACK_COLORS = [
    [(216, 190, 168), (190, 205, 168), (212, 198, 154), (200, 182, 166)],
    [(176, 196, 154), (206, 194, 148), (166, 186, 152), (194, 186, 152)],
    [(156, 178, 148), (178, 190, 148), (150, 172, 146), (168, 184, 150)],
    [(142, 166, 142), (160, 178, 146), (138, 160, 140), (154, 172, 144)],
]
CORE_FALLBACK_COLOR = (138, 161, 141)

TIER_STYLES = {
    "high": {
        "label": "高乔",
        "fill": (46, 92, 62, 58),
        "outline": (28, 66, 47, 255),
        "cross": (28, 66, 47, 255),
        "width": 2.5,
    },
    "mid": {
        "label": "中乔",
        "fill": (92, 138, 76, 52),
        "outline": (58, 110, 68, 255),
        "cross": (52, 98, 62, 255),
        "width": 2.0,
    },
    "low": {
        "label": "低乔",
        "fill": (154, 180, 88, 56),
        "outline": (106, 138, 58, 255),
        "cross": (96, 124, 52, 255),
        "width": 1.65,
    },
    "ball": {
        "label": "灌木球",
        "fill": (198, 126, 58, 80),
        "outline": (162, 82, 34, 255),
        "cross": (146, 70, 28, 255),
        "width": 1.85,
    },
    "fixed": {
        "label": "保留树",
        "fill": (66, 108, 118, 48),
        "outline": (44, 86, 98, 255),
        "cross": (44, 86, 98, 255),
        "width": 1.8,
    },
}

LAYER_TO_TIER = {
    "TREE-HIGH": "high",
    "高乔木": "high",
    "乔木": "high",
    "TREE-MID": "mid",
    "中乔木": "mid",
    "TREE-LOW": "low",
    "低乔木": "low",
    "小乔木": "low",
    "SHRUB-BALL": "ball",
    "灌木球": "ball",
    "保留树": "fixed",
}

DRAW_TIER_ORDER = ("low", "mid", "high", "fixed", "ball")


@lru_cache(maxsize=64)
def _font(px: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/msyh.ttc"]
        if bold
        else ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc"]
    )
    for path in candidates:
        if Path(path).is_file():
            return ImageFont.truetype(path, px)
    return ImageFont.load_default()


def _iter_polygons(geom):
    if geom is None or geom.is_empty:
        return
    if geom.geom_type == "Polygon":
        if geom.area > 1e-8:
            yield geom
    elif hasattr(geom, "geoms"):
        for sub in geom.geoms:
            yield from _iter_polygons(sub)


def _hatch_to_polygons(hatch) -> list[Polygon]:
    exteriors: list[list[tuple[float, float]]] = []
    holes: list[list[tuple[float, float]]] = []
    for idx, path in enumerate(hatch.paths):
        if not hasattr(path, "vertices"):
            continue
        pts = [(float(v[0]), float(v[1])) for v in path.vertices]
        if len(pts) < 3:
            continue
        flags = int(getattr(path, "path_type_flags", 0))
        if idx == 0 or (flags & 1):
            exteriors.append(pts)
        else:
            holes.append(pts)
    if not exteriors:
        return []
    if len(exteriors) == 1:
        poly = Polygon(exteriors[0], holes)
        return list(_iter_polygons(poly if poly.is_valid else poly.buffer(0)))
    result = []
    for ext in exteriors:
        outer_poly = Polygon(ext)
        matched_holes = [h for h in holes if outer_poly.contains(Point(h[0]))]
        poly = Polygon(ext, matched_holes)
        result.extend(_iter_polygons(poly if poly.is_valid else poly.buffer(0)))
    return result


def _extract_hatch_species(hatch) -> str:
    for app_id in ("SHRUB_SPECIES", "RESIDENTIAL_PLANTING"):
        try:
            xdata = hatch.get_xdata(app_id)
        except Exception:
            continue
        strings = [str(tag.value).strip() for tag in xdata if tag.code == 1000 and str(tag.value).strip()]
        if strings:
            return strings[-1]
    return ""


def _species_fill_color(species: str, layer: str, index: int) -> tuple[int, int, int]:
    if species in SPECIES_PALETTE:
        return SPECIES_PALETTE[species]
    for key, rgb in SPECIES_PALETTE.items():
        if key and key in species:
            return rgb
    if layer == "FILL-CORE":
        return CORE_FALLBACK_COLOR
    if layer.startswith("FILL-BAND-"):
        try:
            band_no = max(1, int(layer.split("-")[-1])) - 1
        except ValueError:
            band_no = 0
        row = BAND_FALLBACK_COLORS[band_no % len(BAND_FALLBACK_COLORS)]
        digest = int(hashlib.md5((species or str(index)).encode("utf-8")).hexdigest()[:6], 16)
        return row[digest % len(row)]
    digest = int(hashlib.md5((species or layer or str(index)).encode("utf-8")).hexdigest()[:6], 16)
    row = BAND_FALLBACK_COLORS[1]
    return row[digest % len(row)]


def _flatten_lwpolyline(entity) -> list[tuple[float, float]]:
    pts = [(float(v.x), float(v.y)) for v in make_path(entity).flattening(0.015)]
    if entity.closed and len(pts) >= 2 and pts[0] != pts[-1]:
        pts.append(pts[0])
    return pts


def _read_base_context(base_dxf: Path | None, brief: dict[str, Any] | None) -> dict[str, Any]:
    """Extract site boundary, road/entry hardscape polygons and optional labels for clean underlay."""
    polygons_by_role: list[tuple[str, Polygon]] = []
    if base_dxf is not None and Path(base_dxf).is_file():
        bdoc = ezdxf.readfile(str(base_dxf))
        unclassified_excludes: list[Polygon] = []
        for ent in bdoc.modelspace().query("LWPOLYLINE"):
            if not ent.closed:
                continue
            coords = _flatten_lwpolyline(ent)
            if len(coords) < 4:
                continue
            poly = Polygon(coords)
            if not poly.is_valid:
                poly = poly.buffer(0)
            layer = ent.dxf.layer
            for part in _iter_polygons(poly):
                if any(k in layer for k in ("场地边界", "边界", "SITE", "草坪", "绿地")):
                    polygons_by_role.append(("site", part))
                elif any(k in layer for k in ("入口", "铺装", "广场")):
                    polygons_by_role.append(("entry", part))
                elif any(k in layer for k in ("园路", "道路", "路", "ROAD", "建筑")):
                    polygons_by_role.append(("road", part))
                elif any(k in layer.upper() for k in ("EXCLUDE", "排除", "铺装")):
                    unclassified_excludes.append(part)
        if unclassified_excludes:
            largest_ex = max(unclassified_excludes, key=lambda p: p.area)
            for part in unclassified_excludes:
                role = "road" if part is largest_ex and part.area > 80 else "entry"
                polygons_by_role.append((role, part))
    elif isinstance(brief, dict) and isinstance(brief.get("plantable"), dict):
        plantable = shape(brief["plantable"])
        for part in _iter_polygons(plantable):
            polygons_by_role.append(("site", part))
        wall_geoms = [shape(item) for item in brief.get("wall_edges", []) if isinstance(item, dict)]
        wall_union = unary_union(wall_geoms) if wall_geoms else None
        protected_items = [shape(item) for item in brief.get("protected", []) if isinstance(item, dict)]
        hard_parts = []
        for prot in protected_items:
            if wall_union is not None and not wall_union.is_empty:
                if prot.boundary.intersection(wall_union).length < 0.25:
                    continue
            hard_parts.extend(_iter_polygons(prot))
        if hard_parts:
            largest = max(hard_parts, key=lambda p: p.area)
            for part in hard_parts:
                role = "road" if part is largest and part.area > 80 else "entry"
                polygons_by_role.append((role, part))
    return {"features": polygons_by_role}


def _read_dxf_scene(dxf_path: Path, base_dxf: Path | None = None, brief: dict[str, Any] | None = None) -> dict[str, Any]:
    doc = ezdxf.readfile(str(dxf_path))
    model = doc.modelspace()
    site_polys: list[Polygon] = []
    outer_rings: list[list[tuple[float, float]]] = []
    inset_rings: list[tuple[str, list[tuple[float, float]]]] = []
    dividers: list[list[tuple[float, float]]] = []
    patches: list[tuple[tuple[int, int, int], str, str, Polygon]] = []
    woody: list[dict[str, Any]] = []
    all_coords: list[tuple[float, float]] = []

    for ent in model.query("LWPOLYLINE"):
        layer = ent.dxf.layer
        coords = _flatten_lwpolyline(ent)
        if len(coords) < 2:
            continue
        if layer == "SHRUB-EDGE":
            outer_rings.append(coords)
            all_coords.extend(coords)
        elif layer.startswith("SHRUB-OFFSET-"):
            inset_rings.append((layer, coords))
            all_coords.extend(coords)
        elif layer in ("SITE", "可种绿地") and ent.closed and len(coords) >= 4:
            poly = Polygon(coords)
            if not poly.is_valid:
                poly = poly.buffer(0)
            site_polys.extend(_iter_polygons(poly))
            all_coords.extend(coords)

    for ent in model.query("ARC"):
        pts = [(float(p.x), float(p.y)) for p in ent.flattening(0.008)]
        if len(pts) >= 2:
            dividers.append(pts)
            all_coords.extend(pts)

    for idx, h in enumerate(model.query("HATCH")):
        layer = h.dxf.layer
        species = _extract_hatch_species(h)
        rgb = _species_fill_color(species, layer, idx)
        for poly in _hatch_to_polygons(h):
            patches.append((rgb, species, layer, poly))
            all_coords.extend(poly.exterior.coords)

    for ent in model.query("CIRCLE"):
        layer = ent.dxf.layer
        tier = LAYER_TO_TIER.get(layer)
        if tier is None:
            continue
        cx, cy = float(ent.dxf.center.x), float(ent.dxf.center.y)
        rad = float(ent.dxf.radius)
        woody.append({"tier": tier, "layer": layer, "center": (cx, cy), "radius": rad})
        all_coords.extend([(cx - rad, cy - rad), (cx + rad, cy + rad)])

    base_ctx = _read_base_context(base_dxf, brief)
    for _, poly in base_ctx["features"]:
        all_coords.extend(poly.exterior.coords)

    if all_coords:
        xs = [p[0] for p in all_coords]
        ys = [p[1] for p in all_coords]
        bounds = (min(xs), min(ys), max(xs), max(ys))
    else:
        bounds = (0.0, 0.0, 50.0, 30.0)

    return {
        "base_features": base_ctx["features"],
        "site_polys": site_polys,
        "outer_rings": outer_rings,
        "inset_rings": inset_rings,
        "dividers": dividers,
        "patches": patches,
        "woody": woody,
        "bounds": bounds,
    }


def _choose_scale_bar_m(span_m: float) -> int | float:
    target = span_m * 0.115
    for step in (1, 2, 5, 10, 15, 20, 25, 50, 100):
        if step >= target:
            return step
    return 100


class _PanelCanvas:
    def __init__(self, width_px: int, height_px: int, bounds: tuple[float, float, float, float], oversample: int = 2):
        self.w = width_px
        self.h = height_px
        self.s = oversample
        min_x, min_y, max_x, max_y = bounds
        dx = max(1.0, max_x - min_x)
        dy = max(1.0, max_y - min_y)
        pad_x = dx * 0.045
        pad_y = dy * 0.06
        span_x = dx + 2 * pad_x
        span_y = dy + 2 * pad_y
        self.center = ((min_x + max_x) / 2.0, (min_y + max_y) / 2.0)
        self.ppm = min(width_px / span_x, height_px / span_y)
        self.span_m = width_px / self.ppm
        self.im = Image.new("RGB", (width_px * oversample, height_px * oversample), CANVAS_BG)
        self.draw = ImageDraw.Draw(self.im)

    def pt(self, xy_m: tuple[float, float]) -> tuple[float, float]:
        cx, cy = self.center
        return (
            (self.w / 2.0 + (xy_m[0] - cx) * self.ppm) * self.s,
            (self.h / 2.0 - (xy_m[1] - cy) * self.ppm) * self.s,
        )

    def path(self, coords) -> list[tuple[float, float]]:
        return [self.pt((float(p[0]), float(p[1]))) for p in coords]

    def fill_polygon(self, poly: Polygon, fill_rgb: tuple[int, int, int] | str) -> None:
        if poly.is_empty:
            return
        if not poly.interiors:
            pts = self.path(poly.exterior.coords)
            if len(pts) >= 3:
                self.draw.polygon(pts, fill=fill_rgb)
            return
        mask = Image.new("L", self.im.size, 0)
        pen = ImageDraw.Draw(mask)
        ext_pts = self.path(poly.exterior.coords)
        if len(ext_pts) >= 3:
            pen.polygon(ext_pts, fill=255)
        for hole in poly.interiors:
            hole_pts = self.path(hole.coords)
            if len(hole_pts) >= 3:
                pen.polygon(hole_pts, fill=0)
        self.im.paste(fill_rgb, (0, 0), mask)

    def stroke_line(self, coords, color: str, width_pt: float) -> None:
        pts = self.path(coords)
        if len(pts) >= 2:
            self.draw.line(pts, fill=color, width=max(1, round(width_pt * self.s)), joint="curve")

    def draw_scale_bar(self) -> None:
        meters = _choose_scale_bar_m(self.span_m)
        x = 20 * self.s
        y = (self.h - 15) * self.s
        span = self.ppm * meters * self.s
        self.draw.rectangle((x - 6 * self.s, y - 26 * self.s, x + span + 8 * self.s, y + 6 * self.s), fill=PAPER)
        self.draw.line((x, y, x + span, y), fill=INK, width=2 * self.s)
        for tick_x in (x, x + span):
            self.draw.line((tick_x, y - 5 * self.s, tick_x, y + self.s), fill=INK, width=2 * self.s)
        label = f"{int(meters)} m" if float(meters).is_integer() else f"{meters:g} m"
        self.draw.text((x + span / 2.0, y - 5 * self.s), label, font=_font(14 * self.s), fill=INK, anchor="mb")

    def render_scene(self, scene: dict[str, Any], *, overlay: bool) -> Image.Image:
        lawn_color = LAWN_OVERLAY if overlay else LAWN_LINEWORK
        has_site_base = False
        for role, poly in scene["base_features"]:
            if role == "site":
                self.fill_polygon(poly, lawn_color)
                has_site_base = True
        if not has_site_base:
            for poly in scene["site_polys"]:
                self.fill_polygon(poly, lawn_color)
        for role, poly in scene["base_features"]:
            if role == "road":
                self.fill_polygon(poly, ROAD_FILL)
            elif role == "entry":
                self.fill_polygon(poly, ENTRY_FILL)

        if overlay:
            ordered_patches = sorted(
                scene["patches"],
                key=lambda item: (0 if item[2] == "地被面" else (2 if item[2] == "FILL-CORE" else 1)),
            )
            for rgb, _, _, poly in ordered_patches:
                self.fill_polygon(poly, rgb)

        if scene["base_features"]:
            for role, poly in scene["base_features"]:
                coords = list(poly.exterior.coords)
                self.stroke_line(coords, HARD_STROKE, 1.35 if role == "site" else 1.0)
        else:
            for poly in scene["site_polys"]:
                self.stroke_line(list(poly.exterior.coords), HARD_STROKE, 1.35)
                for hole in poly.interiors:
                    self.stroke_line(list(hole.coords), HARD_STROKE, 1.0)

        for coords in scene["outer_rings"]:
            self.stroke_line(coords, EDGE_COLOR, 2.35)
        for _, coords in scene["inset_rings"]:
            self.stroke_line(coords, INSET_COLOR, 1.55)
        arc_col = ARC_OVERLAY if overlay else ARC_LINEWORK
        arc_w = 1.75 if overlay else 2.35
        for coords in scene["dividers"]:
            self.stroke_line(coords, arc_col, arc_w)

        if overlay and scene["woody"]:
            layer_img = Image.new("RGBA", self.im.size, (0, 0, 0, 0))
            pen = ImageDraw.Draw(layer_img)
            for tier in DRAW_TIER_ORDER:
                style = TIER_STYLES[tier]
                for item in scene["woody"]:
                    if item["tier"] != tier:
                        continue
                    cx, cy = self.pt(item["center"])
                    rad = max(4.5 * self.s, item["radius"] * self.ppm * self.s)
                    stroke_w = max(2, round(style["width"] * self.s))
                    pen.ellipse(
                        (cx - rad, cy - rad, cx + rad, cy + rad),
                        fill=style["fill"],
                        outline=style["outline"],
                        width=stroke_w,
                    )
                    if tier == "ball":
                        inner_r = rad * 0.56
                        pen.ellipse(
                            (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
                            outline=style["outline"],
                            width=max(1, round(1.0 * self.s)),
                        )
                        dot_r = max(1.8 * self.s, rad * 0.14)
                        pen.ellipse(
                            (cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r),
                            fill=style["cross"],
                        )
                    else:
                        tick = max(3.0 * self.s, min(7.0 * self.s, rad * 0.14))
                        pen.line((cx - tick, cy, cx + tick, cy), fill=style["cross"], width=max(1, round(1.2 * self.s)))
                        pen.line((cx, cy - tick, cx, cy + tick), fill=style["cross"], width=max(1, round(1.2 * self.s)))
            self.im = Image.alpha_composite(self.im.convert("RGBA"), layer_img).convert("RGB")
            self.draw = ImageDraw.Draw(self.im)

        self._draw_site_labels(scene)
        self.draw_scale_bar()
        return self.im.resize((self.w, self.h), Image.Resampling.LANCZOS)

    def _draw_site_labels(self, scene: dict[str, Any]) -> None:
        site_polys = [p for role, p in scene["base_features"] if role == "site"] or scene["site_polys"]
        road_polys = [p for role, p in scene["base_features"] if role == "road"]
        entry_polys = [p for role, p in scene["base_features"] if role == "entry"]
        if not road_polys and not entry_polys:
            return
        label_font = _font(15 * self.s)
        for poly in entry_polys:
            pt = poly.representative_point()
            cx, cy = self.pt((pt.x, pt.y))
            self.draw.text((cx, cy), "入口", font=label_font, fill=TEXT, anchor="mm")
        if road_polys:
            road = max(road_polys, key=lambda p: p.area)
            rx0, ry0, rx1, ry1 = road.bounds
            probe = Point(rx0 + (rx1 - rx0) * 0.22, (ry0 + ry1) * 0.5)
            pt = probe if road.contains(probe) else road.representative_point()
            cx, cy = self.pt((pt.x, pt.y))
            self.draw.text((cx, cy), "园路", font=label_font, fill=TEXT, anchor="mm")
        if site_polys:
            lawn = unary_union(site_polys)
            obstacles = [*road_polys, *entry_polys]
            for coords in scene["outer_rings"]:
                if len(coords) >= 4:
                    poly = Polygon(coords)
                    if not poly.is_valid:
                        poly = poly.buffer(0)
                    if not poly.is_empty:
                        obstacles.append(poly)
            if obstacles:
                lawn = lawn.difference(unary_union(obstacles))
            open_parts = list(_iter_polygons(lawn))
            if open_parts:
                main_lawn = max(open_parts, key=lambda p: p.area)
                if main_lawn.area > 60:
                    center_pt = main_lawn.centroid
                    if not main_lawn.contains(center_pt):
                        center_pt = main_lawn.representative_point()
                    cx, cy = self.pt((center_pt.x, center_pt.y))
                    self.draw.text((cx, cy), "草坪", font=label_font, fill=TEXT, anchor="mm")


def _tier_counts_from_scene(scene: dict[str, Any]) -> dict[str, int]:
    counts = {"high": 0, "mid": 0, "low": 0, "ball": 0, "fixed": 0}
    for item in scene["woody"]:
        counts[item["tier"]] = counts.get(item["tier"], 0) + 1
    return counts


def _draw_woody_legend(draw: ImageDraw.ImageDraw, x_start: int, y_mid: int, counts: dict[str, int], balls_enabled: bool) -> None:
    cursor = x_start
    items = [
        ("high", f"高乔 {counts['high']}"),
        ("mid", f"中乔 {counts['mid']}"),
        ("low", f"低乔 {counts['low']}"),
    ]
    if balls_enabled or counts["ball"] > 0:
        items.append(("ball", f"灌木球 {counts['ball']}"))
    for tier, text in items:
        style = TIER_STYLES[tier]
        r = 9 if tier != "ball" else 7
        fill_rgb = tuple(int(c * 0.45 + 250 * 0.55) for c in style["fill"][:3])
        outline_rgb = style["outline"][:3]
        draw.ellipse((cursor, y_mid - r, cursor + 2 * r, y_mid + r), fill=fill_rgb, outline=outline_rgb, width=2)
        if tier == "ball":
            draw.ellipse((cursor + 4, y_mid - 3, cursor + 2 * r - 4, y_mid + 3), fill=outline_rgb)
        draw.text((cursor + 2 * r + 8, y_mid), text, font=_font(18), fill=INK, anchor="lm")
        bbox = draw.textbbox((cursor + 2 * r + 8, y_mid), text, font=_font(18), anchor="lm")
        cursor = int(bbox[2]) + 22
    if not balls_enabled and counts["ball"] == 0:
        draw.text((cursor, y_mid), "灌木球：关闭（0 株）", font=_font(18), fill=TEXT, anchor="lm")


def render_overlay_sheet(
    dxf_path: str | Path,
    output_png: str | Path,
    *,
    report: dict[str, Any] | None = None,
    base_dxf: str | Path | None = None,
    brief: dict[str, Any] | None = None,
    crop_bounds: tuple[float, float, float, float] | None = None,
    title: str | None = None,
    subtitle: str | None = None,
) -> Path:
    """Render the classic 2-panel sheet: left = linework only, right = fills + high/mid/low trees (+ balls)."""
    dxf_p = Path(dxf_path)
    out_p = Path(output_png)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    scene = _read_dxf_scene(dxf_p, Path(base_dxf) if base_dxf else None, brief)
    bounds = crop_bounds or scene["bounds"]
    counts = _tier_counts_from_scene(scene)

    balls_enabled = bool(
        report.get("include_shrub_balls")
        if isinstance(report, dict) and report.get("include_shrub_balls") is not None
        else counts["ball"] > 0
    )

    panel_w, panel_h = 828, 460
    left_img = _PanelCanvas(panel_w, panel_h, bounds).render_scene(scene, overlay=False)
    right_img = _PanelCanvas(panel_w, panel_h, bounds).render_scene(scene, overlay=True)

    board = Image.new("RGB", (1800, 863), PAPER)
    draw = ImageDraw.Draw(board)

    sheet_title = title or "多层灌木线与高/中/低乔木叠图"
    if subtitle:
        sheet_subtitle = subtitle
    else:
        ball_tag = f"开启灌木球（{counts['ball']} 株）" if balls_enabled else "关闭灌木球（自然式多层灌木带过渡）"
        layer_info = ""
        if isinstance(report, dict) and isinstance(report.get("shrub_linework_summary"), dict):
            gl = report["shrub_linework_summary"].get("group_layers") or {}
            if gl:
                layer_info = "　·　各组层数 " + "/".join(f"{k}:{v}层" for k, v in gl.items())
        sheet_subtitle = f"同底同尺 DXF 实图回读　·　{ball_tag}{layer_info}"

    draw.text((52, 33), sheet_title, font=_font(42, True), fill=INK, anchor="lt")
    draw.text((54, 98), sheet_subtitle, font=_font(21), fill=TEXT, anchor="lt")

    left_label = "关闭乔木与填充"
    right_label = "开启分种填充、高/中/低乔木与灌木球" if balls_enabled else "开启分种填充与高/中/低乔木（无灌木球）"
    left_caption = (
        f"{len(scene['outer_rings'])} 个外圈，{len(scene['inset_rings'])} 个内偏闭圈，"
        f"{len(scene['dividers'])} 条短圆弧仅跨相邻两圈。"
    )
    trees_total = counts["high"] + counts["mid"] + counts["low"]
    if balls_enabled:
        right_caption = (
            f"高乔 {counts['high']}、中乔 {counts['mid']}、低乔 {counts['low']}（共 {trees_total} 株）"
            f" + 灌木球 {counts['ball']} 株，按灌木环带由内到外分级落位。"
        )
    else:
        right_caption = (
            f"高乔 {counts['high']}、中乔 {counts['mid']}、低乔 {counts['low']}（共 {trees_total} 株），"
            "灌木球关闭（0 株），由外低→内高多层灌木带与低乔承接。"
        )

    for x_pos, img, p_label, p_cap in (
        (52, left_img, left_label, left_caption),
        (920, right_img, right_label, right_caption),
    ):
        draw.line((x_pos, 154, x_pos + panel_w, 154), fill=RULE, width=2)
        draw.text((x_pos, 172), p_label, font=_font(27, True), fill=INK, anchor="lt")
        board.paste(img, (x_pos, 226))
        draw.rectangle((x_pos, 226, x_pos + panel_w - 1, 226 + panel_h - 1), outline=RULE, width=1)
        draw.text((x_pos, 706), p_cap, font=_font(19), fill=INK, anchor="lt")

    for lx, lname, lcolor in ((54, "外圈", EDGE_COLOR), (218, "内偏圈", INSET_COLOR), (412, "短圆弧分种", ARC_LINEWORK)):
        draw.line((lx, 796, lx + 40, 796), fill=lcolor, width=4 if lcolor == EDGE_COLOR else 3)
        draw.text((lx + 50, 796), lname, font=_font(19), fill=INK, anchor="lm")

    _draw_woody_legend(draw, 920, 796, counts, balls_enabled)
    board.save(out_p, dpi=(180, 180))
    return out_p


def render_comparison_sheet(
    variants: list[dict[str, Any]],
    output_png: str | Path,
    *,
    base_dxf: str | Path | None = None,
    brief: dict[str, Any] | None = None,
    crop_bounds: tuple[float, float, float, float] | None = None,
    title: str = "多层次灌木线与高/中/低乔木同尺对照",
    subtitle: str = "同一底图、同一比例回读对比",
    overlay: bool = True,
) -> Path:
    """Render 2, 3 or 4 DXF variants in identical world-space framing and scale."""
    if not 2 <= len(variants) <= 4:
        raise ValueError("render_comparison_sheet 支持 2 至 4 组对照方案")
    out_p = Path(output_png)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    scenes = []
    all_bounds = []
    for item in variants:
        sc = _read_dxf_scene(
            Path(item["dxf"]),
            Path(item["base_dxf"]) if item.get("base_dxf") else (Path(base_dxf) if base_dxf else None),
            item.get("brief", brief),
        )
        scenes.append(sc)
        all_bounds.append(sc["bounds"])

    if crop_bounds is not None:
        shared_bounds = crop_bounds
    else:
        shared_bounds = (
            min(b[0] for b in all_bounds),
            min(b[1] for b in all_bounds),
            max(b[2] for b in all_bounds),
            max(b[3] for b in all_bounds),
        )

    count_n = len(variants)
    if count_n == 2:
        board_w, panel_w, panel_h, gap, margin = 1800, 828, 460, 40, 52
        cols, rows, row_step = 2, 1, 0
        board_h = 226 + panel_h + 185
    elif count_n == 3:
        board_w, panel_w, panel_h, gap, margin = 2280, 696, 430, 44, 52
        cols, rows, row_step = 3, 1, 0
        board_h = 226 + panel_h + 185
    else:
        board_w, panel_w, panel_h, gap, margin = 1800, 828, 440, 40, 52
        cols, rows, row_step = 2, 2, 440 + 168
        board_h = 226 + row_step + panel_h + 175

    board = Image.new("RGB", (board_w, board_h), PAPER)
    draw = ImageDraw.Draw(board)
    draw.text((margin, 33), title, font=_font(42, True), fill=INK, anchor="lt")
    draw.text((margin + 2, 98), subtitle, font=_font(21), fill=TEXT, anchor="lt")

    merged_counts = {"high": 0, "mid": 0, "low": 0, "ball": 0, "fixed": 0}
    any_balls = False
    for idx, (item, sc) in enumerate(zip(variants, scenes)):
        col = idx % cols
        row = idx // cols
        x_pos = margin + col * (panel_w + gap)
        y_top = 154 + row * row_step
        y_panel = 226 + row * row_step
        use_overlay = item.get("overlay", overlay)
        img = _PanelCanvas(panel_w, panel_h, shared_bounds).render_scene(sc, overlay=use_overlay)
        c = _tier_counts_from_scene(sc)
        for k in merged_counts:
            merged_counts[k] = max(merged_counts[k], c[k])
        if c["ball"] > 0:
            any_balls = True
        draw.line((x_pos, y_top, x_pos + panel_w, y_top), fill=RULE, width=2)
        draw.text((x_pos, y_top + 18), item["label"], font=_font(25, True), fill=INK, anchor="lt")
        board.paste(img, (x_pos, y_panel))
        draw.rectangle((x_pos, y_panel, x_pos + panel_w - 1, y_panel + panel_h - 1), outline=RULE, width=1)
        cap_y = y_panel + panel_h + 18
        for line_i, line_txt in enumerate(str(item.get("caption", "")).splitlines()[:2]):
            draw.text((x_pos, cap_y + line_i * 28), line_txt, font=_font(18), fill=INK if line_i == 0 else TEXT, anchor="lt")

    legend_y = board_h - 52
    for lx, lname, lcolor in ((margin + 2, "外圈", EDGE_COLOR), (margin + 166, "内偏圈", INSET_COLOR), (margin + 360, "短圆弧分种", ARC_LINEWORK)):
        draw.line((lx, legend_y, lx + 40, legend_y), fill=lcolor, width=4 if lcolor == EDGE_COLOR else 3)
        draw.text((lx + 50, legend_y), lname, font=_font(19), fill=INK, anchor="lm")

    legend_right_x = margin + 590 if count_n == 3 else 620
    if overlay:
        cursor = legend_right_x
        for tier, label in (("high", "高乔"), ("mid", "中乔"), ("low", "低乔"), *( [("ball", "灌木球")] if any_balls else [] )):
            style = TIER_STYLES[tier]
            r = 9 if tier != "ball" else 7
            fill_rgb = tuple(int(v * 0.45 + 250 * 0.55) for v in style["fill"][:3])
            outline_rgb = style["outline"][:3]
            draw.ellipse((cursor, legend_y - r, cursor + 2 * r, legend_y + r), fill=fill_rgb, outline=outline_rgb, width=2)
            if tier == "ball":
                draw.ellipse((cursor + 4, legend_y - 3, cursor + 2 * r - 4, legend_y + 3), fill=outline_rgb)
            draw.text((cursor + 2 * r + 8, legend_y), label, font=_font(19), fill=INK, anchor="lm")
            bbox = draw.textbbox((cursor + 2 * r + 8, legend_y), label, font=_font(19), anchor="lm")
            cursor = int(bbox[2]) + 26
        note_text = "树圈与灌木球按实尺冠幅绘制，全部从 DXF/DWG 原坐标回读。"
        note_box = draw.textbbox((0, 0), note_text, font=_font(18))
        if cursor + 24 + (note_box[2] - note_box[0]) <= board_w - margin:
            draw.text((board_w - margin, legend_y), note_text, font=_font(18), fill=TEXT, anchor="rm")

    board.save(out_p, dpi=(180, 180))
    return out_p


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dxf", type=Path, help="Input DXF produced by shrub_linework / layered-planting.")
    parser.add_argument("output", type=Path, help="Destination PNG sheet path.")
    parser.add_argument("--report", type=Path, default=None, help="Optional JSON report for captions.")
    parser.add_argument("--base-dxf", type=Path, default=None, help="Optional base CAD DXF underlay.")
    parser.add_argument("--brief", type=Path, default=None, help="Optional brief JSON for site/road underlay.")
    parser.add_argument("--title", default=None)
    parser.add_argument("--subtitle", default=None)
    args = parser.parse_args()
    report_data = json.loads(args.report.read_text("utf-8")) if args.report else None
    brief_data = json.loads(args.brief.read_text("utf-8-sig")) if args.brief else None
    render_overlay_sheet(
        args.dxf,
        args.output,
        report=report_data,
        base_dxf=args.base_dxf,
        brief=brief_data,
        title=args.title,
        subtitle=args.subtitle,
    )


if __name__ == "__main__":
    main()

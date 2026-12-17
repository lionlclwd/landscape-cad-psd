"""Generate style-authentic atmospheric, paper-grain, ink-mist, and night-lighting layers for PSD stacks."""
from __future__ import annotations

from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from site_light import mask_for


def _paper_tooth(width: int, height: int, seed: int, scale: int = 3, contrast: float = 0.08, warm_rgb=(248, 244, 234)) -> Image.Image:
    rng = np.random.default_rng(seed)
    sw, sh = max(16, width // scale), max(16, height // scale)
    coarse = rng.normal(0.0, 1.0, (max(8, sh // 4), max(8, sw // 4))).astype(np.float32)
    fine = rng.normal(0.0, 1.0, (sh, sw)).astype(np.float32)
    coarse_img = Image.fromarray(np.clip((coarse * 0.25 + 0.5) * 255, 0, 255).astype(np.uint8), "L").resize((sw, sh), Image.Resampling.BICUBIC)
    combined = 0.55 * (np.asarray(coarse_img, dtype=np.float32) / 255.0 - 0.5) + 0.45 * np.clip(fine * 0.22, -0.5, 0.5)
    tone = np.clip(1.0 + combined * contrast * 2.2, 0.72, 1.04)
    base = np.empty((sh, sw, 3), dtype=np.uint8)
    for idx, ch in enumerate(warm_rgb):
        base[:, :, idx] = np.clip(ch * tone, 0, 255).astype(np.uint8)
    return Image.fromarray(base, "RGB").resize((width, height), Image.Resampling.BILINEAR)


def _render_watercolor_wash(frame: list[int], geom: dict, opacity: float, out: Path) -> list[dict]:
    left, top, right, bottom = frame
    width, height = right - left, bottom - top
    paper = _paper_tooth(width, height, seed=3103, scale=4, contrast=0.14, warm_rgb=(252, 247, 236))
    # Add gentle wet-on-wet organic pigment blooms inside lawn & water zones
    rng = np.random.default_rng(3109)
    sw, sh = max(32, width // 8), max(32, height // 8)
    wash = np.full((sh, sw, 3), 255.0, dtype=np.float32)
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    bloom_colors = [
        np.array([232.0, 242.0, 214.0]),
        np.array([247.0, 236.0, 212.0]),
        np.array([224.0, 239.0, 242.0]),
        np.array([238.0, 243.0, 224.0]),
    ]
    for idx in range(28):
        cx = rng.uniform(0, sw)
        cy = rng.uniform(0, sh)
        rad = rng.uniform(min(sw, sh) * 0.08, min(sw, sh) * 0.24)
        dist2 = ((xx - cx) ** 2 + (yy - cy) ** 2) / (rad ** 2)
        falloff = np.exp(-0.85 * dist2) * rng.uniform(0.30, 0.58)
        col = bloom_colors[idx % len(bloom_colors)]
        wash = wash * (1.0 - falloff[:, :, None]) + col[None, None, :] * falloff[:, :, None]
    wash_img = Image.fromarray(np.clip(wash, 0, 255).astype(np.uint8), "RGB").resize((width, height), Image.Resampling.BICUBIC)
    blended = Image.blend(paper, wash_img, 0.52).convert("RGBA")
    path = out / "style-atmosphere-watercolor.png"
    blended.save(path, compress_level=1)
    return [{
        "name": "水彩冷压纸纹与水色晕染",
        "left": left,
        "top": top,
        "file": str(path),
        "blend_mode": "multiply",
        "layer_opacity": max(24, min(220, round(255 * opacity))),
        "atmosphere_layer": True,
    }]


def _render_xuan_ink_mist(frame: list[int], geom: dict, opacity: float, out: Path) -> list[dict]:
    left, top, right, bottom = frame
    width, height = right - left, bottom - top
    paper = _paper_tooth(width, height, seed=4104, scale=4, contrast=0.12, warm_rgb=(246, 243, 234))
    # Subtle horizontal Xuan rice-paper fiber + soft misty shoreline halo along water
    arr = np.asarray(paper, dtype=np.float32)
    sw, sh = max(32, width // 6), max(32, height // 6)
    rng = np.random.default_rng(4111)
    fiber = rng.normal(0.0, 1.0, (sh, max(8, sw // 6))).astype(np.float32)
    fiber_img = Image.fromarray(np.clip((fiber * 0.18 + 0.5) * 255, 0, 255).astype(np.uint8), "L").resize((width, height), Image.Resampling.BILINEAR)
    f_arr = (np.asarray(fiber_img, dtype=np.float32) / 255.0 - 0.5) * 14.0
    arr = np.clip(arr + f_arr[:, :, None], 0, 255)

    # Subtle celadon ink wash around water edges
    water = geom.get("water_context") or []
    if water:
        w_mask = mask_for(water, geom.get("site") or [], frame)
        w_small = w_mask.resize((sw, sh), Image.Resampling.BILINEAR)
        w_blur = np.asarray(w_small.filter(ImageFilter.GaussianBlur(max(4, min(sw, sh) // 26))), dtype=np.float32) / 255.0
        w_core = np.asarray(w_small, dtype=np.float32) / 255.0
        shore_band = np.clip((w_blur * (1.0 - 0.55 * w_core)) * 1.4, 0.0, 1.0)
        shore_full = np.asarray(Image.fromarray(np.clip(shore_band * 255, 0, 255).astype(np.uint8), "L").resize((width, height), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
        celadon_ink = np.array([178.0, 202.0, 196.0], dtype=np.float32)
        arr = arr * (1.0 - 0.34 * shore_full[:, :, None]) + celadon_ink[None, None, :] * (0.34 * shore_full[:, :, None])

    path = out / "style-atmosphere-xuan.png"
    Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB").convert("RGBA").save(path, compress_level=1)
    return [{
        "name": "宣纸肌理与青绿烟波",
        "left": left,
        "top": top,
        "file": str(path),
        "blend_mode": "multiply",
        "layer_opacity": max(24, min(220, round(255 * opacity))),
        "atmosphere_layer": True,
    }]


def _render_matte_paper(frame: list[int], opacity: float, out: Path) -> list[dict]:
    left, top, right, bottom = frame
    width, height = right - left, bottom - top
    paper = _paper_tooth(width, height, seed=1101, scale=3, contrast=0.06, warm_rgb=(250, 249, 245))
    path = out / "style-atmosphere-matte.png"
    paper.convert("RGBA").save(path, compress_level=1)
    return [{
        "name": "极简哑光纸面微纹",
        "left": left,
        "top": top,
        "file": str(path),
        "blend_mode": "multiply",
        "layer_opacity": max(16, min(140, round(255 * opacity))),
        "atmosphere_layer": True,
    }]


def _render_night_lighting(frame: list[int], geom: dict, trees: list[dict], center, radius: float, opacity: float, out: Path) -> list[dict]:
    """Paint warm golden architectural light pools on plazas, walkways, focal trees, and waterfront shimmer."""
    left, top, right, bottom = frame
    width, height = right - left, bottom - top
    scale = 4
    sw, sh = max(64, width // scale), max(64, height // scale)
    canvas = np.zeros((sh, sw, 3), dtype=np.float32)
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)

    def add_glow(px: float, py: float, rad_px: float, rgb: tuple[float, float, float], intensity: float) -> None:
        gx = (px - left) / scale
        gy = (py - top) / scale
        rr = max(6.0, rad_px / scale)
        x0 = max(0, int(gx - rr * 2.6))
        x1 = min(sw, int(gx + rr * 2.6) + 1)
        y0 = max(0, int(gy - rr * 2.6))
        y1 = min(sh, int(gy + rr * 2.6) + 1)
        if x0 >= x1 or y0 >= y1:
            return
        sub_x = xx[y0:y1, x0:x1] - gx
        sub_y = yy[y0:y1, x0:x1] - gy
        dist2 = (sub_x * sub_x + sub_y * sub_y) / (rr * rr)
        glow = np.exp(-0.65 * dist2) * intensity
        col = np.array(rgb, dtype=np.float32)
        canvas[y0:y1, x0:x1] += glow[:, :, None] * col[None, None, :]

    # 1. Warm architectural wash along paving/plazas and walking paths
    paving_items = list(geom.get("paving") or []) + list(geom.get("hardscape_paving") or [])
    if paving_items:
        p_mask = mask_for(paving_items, [], frame).resize((sw, sh), Image.Resampling.BILINEAR)
        p_soft = np.asarray(p_mask.filter(ImageFilter.GaussianBlur(max(4, min(sw, sh) // 48))), dtype=np.float32) / 255.0
        p_core = np.asarray(p_mask, dtype=np.float32) / 255.0
        path_glow = np.clip(0.32 * p_core + 0.42 * p_soft, 0.0, 1.0)
        canvas += path_glow[:, :, None] * np.array([150.0, 108.0, 48.0], dtype=np.float32)[None, None, :]

    # 2. Primary hero plaza golden radial floodlight
    if center is not None:
        add_glow(center[0], center[1], max(radius * 1.15, min(width, height) * 0.16), (255.0, 206.0, 118.0), 0.72)
        add_glow(center[0], center[1], max(radius * 0.45, min(width, height) * 0.06), (255.0, 232.0, 168.0), 0.48)

    # 3. Warm golden node lanterns along paving centroids and focal trees
    for idx, item in enumerate(paving_items):
        loops = item.get("loops") or []
        if not loops or not loops[0]:
            continue
        pts = np.asarray(loops[0], dtype=np.float32)
        cx, cy = float(pts[:, 0].mean()), float(pts[:, 1].mean())
        span = float(max(np.ptp(pts[:, 0]), np.ptp(pts[:, 1])))
        if span > 45:
            add_glow(cx, cy, min(260.0, max(70.0, span * 0.34)), (248.0, 192.0, 98.0), 0.42)

    focal_trees = [t for t in trees if t.get("is_focal_tree") or t.get("presentation_accent")]
    if not focal_trees:
        focal_trees = trees[:: max(1, len(trees) // 16)] if trees else []
    for tree in focal_trees[:28]:
        cx, cy = tree["center"]
        rad = max(36.0, float(tree.get("r", 24.0)) * 2.1)
        add_glow(cx, cy, rad, (255.0, 212.0, 126.0), 0.56)

    # 4. Cool sapphire moonlight reflection on water
    water = geom.get("water_context") or []
    if water:
        w_mask = mask_for(water, geom.get("site") or [], frame).resize((sw, sh), Image.Resampling.BILINEAR)
        w_soft = np.asarray(w_mask.filter(ImageFilter.GaussianBlur(max(5, min(sw, sh) // 36))), dtype=np.float32) / 255.0
        w_core = np.asarray(w_mask, dtype=np.float32) / 255.0
        shimmer = np.clip(w_core * (0.42 + 0.35 * (1.0 - w_soft)), 0.0, 1.0)
        canvas += shimmer[:, :, None] * np.array([32.0, 74.0, 114.0], dtype=np.float32)[None, None, :]

    # Soft-compress highlights smoothly so light cores stay warm and creamy
    rgb = np.clip(255.0 * (1.0 - np.exp(-canvas / 195.0)), 0, 255).astype(np.uint8)
    glow_img = Image.fromarray(rgb, "RGB").resize((width, height), Image.Resampling.BICUBIC).convert("RGBA")
    locked = [face for face in geom.get('activities', []) if 'locked_color' in face]
    if locked:
        glow_img.paste((0, 0, 0, 255), (0, 0, width, height), mask_for(locked, [], frame))
    path = out / "style-atmosphere-night-lighting.png"
    glow_img.save(path, compress_level=1)
    return [{
        "name": "夜景暖金光带与节点泛光",
        "left": left,
        "top": top,
        "file": str(path),
        "blend_mode": "screen",
        "layer_opacity": max(64, min(255, round(255 * opacity))),
        "atmosphere_layer": True,
    }]


def build_style_atmosphere(
    surface_style: dict | None,
    frame: list[int],
    geom: dict,
    trees: list[dict],
    center,
    radius: float,
    out: Path,
) -> list[dict]:
    if not surface_style:
        return []
    mode = (surface_style.get("atmosphere") or "none").strip()
    opacity = float(surface_style.get("atmosphere_opacity", 0.0) or 0.0)
    if mode in ("none", "flat_clean") or opacity <= 0.01:
        return []
    if mode == "watercolor_wash":
        return _render_watercolor_wash(frame, geom, opacity, out)
    if mode == "xuan_ink_mist":
        return _render_xuan_ink_mist(frame, geom, opacity, out)
    if mode in ("matte_paper", "topo_contour"):
        return _render_matte_paper(frame, opacity, out)
    if mode == "night_lighting":
        return _render_night_lighting(frame, geom, trees, center, radius, opacity, out)
    return []

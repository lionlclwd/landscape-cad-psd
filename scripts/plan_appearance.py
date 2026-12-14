"""Match like-for-like surfaces without changing the target plan's masks."""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage as ndi

from plan_pixel_roles import IDS
from reference_materials import material_statistics


def _texture_patch(reference, mask):
    # The largest inscribed square avoids including a neighboring material.
    distance = ndi.distance_transform_cdt(np.pad(mask, 1), metric="chessboard")[1:-1, 1:-1]
    radius = min(int(distance.max()) - 1, 96)
    if radius < 5:
        return None, None
    y, x = np.unravel_index(distance.argmax(), distance.shape)
    box = [int(x - radius), int(y - radius), int(x + radius), int(y + radius)]
    patch = reference.crop(box).convert("RGB")
    details = dict(bbox=box, **material_statistics(patch))
    light = patch.convert("L")
    high = np.asarray(light, dtype=np.float32) - np.asarray(light.filter(ImageFilter.GaussianBlur(3)))
    # Remove outlier strokes. Mirrored edges keep the fine relief continuous.
    high = np.clip(high, *np.percentile(high, (2, 98)))
    return np.pad(high, ((0, high.shape[0]), (0, high.shape[1])), mode="symmetric"), details


def _measure(pixels):
    values = pixels.astype(np.float32)
    luma = values @ np.array([.299, .587, .114], dtype=np.float32)
    return dict(rgb_median=np.rint(np.median(values, axis=0)).astype(int).tolist(),
                luminance_p10_p90=np.percentile(luma, (10, 90)).round(2).tolist())


def _recolor(pixels, source, target):
    low, high = source["luminance_p10_p90"]
    t_low, t_high = target["luminance_p10_p90"]
    gain = np.clip((high - low) / max(1, t_high - t_low), .55, 1.8)
    values = pixels.astype(np.float32) - np.asarray(target["rgb_median"], dtype=np.float32)
    return values * np.float32(gain) + np.asarray(source["rgb_median"], dtype=np.float32)


def _bank_style(reference, source_map, output, target_map):
    """Measure light strokes along planted shorelines, excluding the page edge."""
    def bank(classes, reach):
        water = classes == IDS["water"]
        plants = np.isin(classes, [IDS["lawn"], IDS["groundcover"]])
        edge = water & ~ndi.binary_erosion(water, border_value=1)
        return edge & ndi.binary_dilation(plants, iterations=reach)

    edge = bank(source_map, 5)
    if edge.sum() < 24:
        return None
    white = (reference[:, :, :3].min(axis=2) >= 232) & (reference[:, :, 3] >= 200)
    stroke = white & ndi.binary_dilation(edge, iterations=3)
    coverage = np.count_nonzero(edge & ndi.binary_dilation(stroke, iterations=2)) / edge.sum()
    if coverage < .55:
        return None
    width = float(stroke.sum() / edge.sum())
    if not .45 <= width <= 3:
        return None
    scaled = min(3, max(1, round(width * (max(target_map.shape) / max(source_map.shape))**.5)))
    pixels = bank(target_map, scaled + 3)
    water = target_map == IDS["water"]
    # Leave a core of water visible on narrow streams and omit isolated blue specks.
    core = ndi.binary_erosion(water, iterations=scaled + 1, border_value=1)
    pixels &= ndi.binary_dilation(core, iterations=scaled + 2)
    if not pixels.any():
        return None
    if scaled > 1:
        pixels = ndi.binary_dilation(pixels, iterations=scaled - 1, mask=water)
    ink = np.median(reference[stroke, :3], axis=0).astype(np.uint8)
    opacity = ndi.gaussian_filter(pixels.astype(np.float32), .65)
    pixels = water & (opacity > .08)
    blend = opacity[pixels, None]
    output[pixels, :3] = np.rint(ink * blend + output[pixels, :3] * (1 - blend)).astype(np.uint8)
    target_map[pixels] = IDS["linework"]
    return dict(reference_width_px=round(width, 2), coverage=round(float(coverage), 3),
                target_width_px=scaled, rgb=ink.tolist(), pixels=int(pixels.sum()))


def transfer_appearance(reference, reference_map, target, target_map):
    """Apply measured tones and fine texture inside each corresponding target class."""
    source = np.asarray(reference)
    output = np.array(target)
    report = {"matched": {}, "preserved": []}
    for role, index in IDS.items():
        dest = target_map == index
        if not dest.any():
            continue
        mask = reference_map == index
        if (role in ("unclassified", "accent", "linework") or mask.sum() < max(64, mask.size // 2000)
                or not ndi.binary_erosion(mask, iterations=2).any()):
            report["preserved"].append(role)
            continue
        before = output[dest, :3]
        sample = _measure(source[mask, :3])
        original = _measure(before)
        changed = _recolor(before, sample, original)
        patch = None
        if role not in ("background", "building"):
            texture, patch = _texture_patch(reference, mask)
            if texture is not None and patch["fine_contrast_rms"] > .5:
                y, x = np.nonzero(dest)
                detail = texture[y % texture.shape[0], x % texture.shape[1]]
                changed += detail[:, None] * .85
        output[dest, :3] = np.rint(changed).clip(0, 255).astype(np.uint8)
        report["matched"][role] = dict(reference=sample, before=original, after=_measure(output[dest, :3]),
                                       texture_sample=patch)
    if not report["matched"]:
        raise ValueError("No matching material regions. Check the reference and target plans.")
    report["shoreline"] = _bank_style(source, reference_map, output, target_map)
    if report["shoreline"] and "water" in report["matched"]:
        report["matched"]["water"]["after"] = _measure(output[target_map == IDS["water"], :3])
    return Image.fromarray(output), report

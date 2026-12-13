"""Audit landscape-plan training references without changing source artwork."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
import math
import re
import statistics
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from _io_utils import configure_utf8_stdio

SOURCE_PRIORITY = {
    "published_figure": 0,
    "psd_composite": 1,
    "unlinked_review_image": 2,
}

NON_PLAN_METADATA_RE = re.compile(
    r"免抠|植物平面|平面树木|素材拼版|剖面图|立面图|轴测图|结构图|首层平面|餐厅平面|\b(?:section|sections|elevation|elevations|axonometric|axonometry)\b",
    re.I,
)

AUTO_EXCLUDE_FLAGS = {
    "very_low_render_legibility",
    "near_monochrome",
    "low_resolution_for_style_study",
    "non_plan_caption_or_filename",
    "visual_plant_or_asset_sheet",
    "multi_hue_clutter_or_garish_palette",
    "auto_detected_duplicate",
    "animated_gif_not_static_plan",
    "photo_or_perspective_not_plan",
    "multi_photo_grid_collage",
}

REVIEW_WARNING_FLAGS = {
    "oversaturated_or_garish_color_risk",
    "low_landscape_color_dominance",
    "dark_context_may_reduce_plan_legibility",
    "mostly_white_with_limited_color_information",
    "low_global_contrast_and_sparse_edges",
    "extreme_aspect_ratio",
    "published_image_hash_mismatch",
    "reviewed_label_image_hash_mismatch",
}


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def normalized_figure_path(url: str | None) -> str:
    return unquote(urlsplit(url or "").path).rstrip("/")


def pixel_values(image: Image.Image) -> list[tuple[int, int, int]]:
    if hasattr(image, "get_flattened_data"):
        return list(image.get_flattened_data())
    return list(image.getdata())


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(round((len(ordered) - 1) * fraction), len(ordered) - 1)]


def open_normalized_rgb(path: Path) -> Image.Image:
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source)
        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            background = Image.new("RGBA", rgba.size, "white")
            return Image.alpha_composite(background, rgba).convert("RGB")
        return image.convert("RGB")


def compute_dhash(image: Image.Image, hash_size: int = 8) -> int:
    gray = image.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    arr = np.asarray(gray, dtype=np.uint8)
    diff = arr[:, :-1] > arr[:, 1:]
    bits = 0
    for flag in diff.ravel():
        bits = (bits << 1) | int(flag)
    return bits


def compute_center_dhash(image: Image.Image, crop_fraction: float = 0.70, hash_size: int = 8) -> int:
    w, h = image.size
    margin_x = max(0, int(round(w * (1.0 - crop_fraction) * 0.5)))
    margin_y = max(0, int(round(h * (1.0 - crop_fraction) * 0.5)))
    if w - 2 * margin_x >= 16 and h - 2 * margin_y >= 16:
        cropped = image.crop((margin_x, margin_y, w - margin_x, h - margin_y))
    else:
        cropped = image
    return compute_dhash(cropped, hash_size=hash_size)


def hamming_distance(first_hash: int, second_hash: int) -> int:
    return (first_hash ^ second_hash).bit_count()


def resized_rgb_mae(
    path_a: Path,
    path_b: Path,
    size: tuple[int, int] = (128, 128),
    *,
    thumb_a: np.ndarray | None = None,
    thumb_b: np.ndarray | None = None,
) -> float:
    arr_a = thumb_a if thumb_a is not None else np.asarray(
        open_normalized_rgb(path_a).resize(size, Image.Resampling.LANCZOS), dtype=np.uint8
    )
    arr_b = thumb_b if thumb_b is not None else np.asarray(
        open_normalized_rgb(path_b).resize(size, Image.Resampling.LANCZOS), dtype=np.uint8
    )
    return float(np.abs(arr_a.astype(np.int16) - arr_b.astype(np.int16)).mean())


def has_non_plan_metadata(candidate: dict) -> bool:
    combined = f"{candidate.get('title', '')} {candidate.get('caption', '')}"
    return bool(NON_PLAN_METADATA_RE.search(combined))


def _foreground_sprite_metrics(near_white: np.ndarray) -> tuple[int, float]:
    height, width = near_white.shape
    target_w = min(160, width)
    target_h = max(1, round(target_w * height / max(1, width)))
    fg_img = Image.fromarray((~near_white).astype(np.uint8) * 255).resize(
        (target_w, target_h), Image.Resampling.NEAREST
    )
    fg = np.asarray(fg_img) > 127
    hs, ws = fg.shape
    total = max(1, hs * ws)
    visited = np.zeros((hs, ws), dtype=bool)
    isolated_sprites = 0
    largest_area = 0
    for r in range(hs):
        row_fg = fg[r]
        row_vis = visited[r]
        for c in range(ws):
            if not row_fg[c] or row_vis[c]:
                continue
            stack = [(r, c)]
            visited[r, c] = True
            area = 0
            r0 = r1 = r
            c0 = c1 = c
            while stack:
                cr, cc = stack.pop()
                area += 1
                if cr < r0:
                    r0 = cr
                elif cr > r1:
                    r1 = cr
                if cc < c0:
                    c0 = cc
                elif cc > c1:
                    c1 = cc
                if cr > 0 and fg[cr - 1, cc] and not visited[cr - 1, cc]:
                    visited[cr - 1, cc] = True
                    stack.append((cr - 1, cc))
                if cr + 1 < hs and fg[cr + 1, cc] and not visited[cr + 1, cc]:
                    visited[cr + 1, cc] = True
                    stack.append((cr + 1, cc))
                if cc > 0 and fg[cr, cc - 1] and not visited[cr, cc - 1]:
                    visited[cr, cc - 1] = True
                    stack.append((cr, cc - 1))
                if cc + 1 < ws and fg[cr, cc + 1] and not visited[cr, cc + 1]:
                    visited[cr, cc + 1] = True
                    stack.append((cr, cc + 1))
            if area < 20:
                continue
            if area > largest_area:
                largest_area = area
            area_frac = area / total
            bh = r1 - r0 + 1
            bw = c1 - c0 + 1
            aspect = max(bh, bw) / max(1, min(bh, bw))
            bbox_fill = area / (bh * bw)
            if 0.001 <= area_frac <= 0.12 and aspect <= 2.2 and bbox_fill >= 0.35:
                isolated_sprites += 1
    return isolated_sprites, largest_area / total


def _count_interior_grid_bands(line_ratios: np.ndarray) -> tuple[int, list[tuple[int, int]]]:
    n = len(line_ratios)
    lo, hi = int(n * 0.12), int(n * 0.88)
    bands: list[tuple[int, int]] = []
    in_band = False
    start = 0
    max_band = max(10, int(n * 0.055))
    for idx in range(lo, hi):
        if line_ratios[idx] >= 0.85 and not in_band:
            in_band = True
            start = idx
        elif line_ratios[idx] < 0.85 and in_band:
            in_band = False
            if 1 <= (idx - start) <= max_band:
                before = float(line_ratios[max(0, start - 12):start].mean()) if start > 0 else 1.0
                after = float(line_ratios[idx:min(n, idx + 12)].mean()) if idx < n else 1.0
                if before < 0.45 and after < 0.45:
                    bands.append((start, idx))
    return len(bands), bands


def _active_canvas_bbox(hsv: np.ndarray, near_white: np.ndarray, dark_mask: np.ndarray) -> tuple[int, int, int, int]:
    h, w = near_white.shape
    bh = max(1, h // 20)
    bw = max(1, w // 20)
    border = np.zeros_like(near_white, dtype=bool)
    border[:bh, :] = True
    border[-bh:, :] = True
    border[:, :bw] = True
    border[:, -bw:] = True
    if float(near_white[border].mean()) >= 0.90:
        fg = ~near_white
    elif float(dark_mask[border].mean()) >= 0.90:
        fg = ~dark_mask
    else:
        return 0, 0, w, h
    row_has = np.any(fg, axis=1)
    col_has = np.any(fg, axis=0)
    if not np.any(row_has) or not np.any(col_has):
        return 0, 0, w, h
    r0, r1 = int(np.argmax(row_has)), int(h - np.argmax(row_has[::-1]))
    c0, c1 = int(np.argmax(col_has)), int(w - np.argmax(col_has[::-1]))
    if (r1 - r0) < max(16, h // 10) or (c1 - c0) < max(16, w // 10):
        return 0, 0, w, h
    return c0, r0, c1, r1


def _extract_features_and_thumb(path: Path) -> tuple[dict, np.ndarray]:
    is_animated_image = False
    frame_count = 1
    with Image.open(path) as probe:
        frame_count = int(getattr(probe, "n_frames", 1) or 1)
        is_animated_image = bool(getattr(probe, "is_animated", False) and frame_count > 1)
    image = open_normalized_rgb(path)
    original_width, original_height = image.size
    dhash_value = compute_dhash(image)
    center_dhash_value = compute_center_dhash(image)
    thumb128 = np.asarray(image.resize((128, 128), Image.Resampling.LANCZOS), dtype=np.uint8)
    image.thumbnail((320, 320), Image.Resampling.LANCZOS)
    sample_width, sample_height = image.size
    hsv = np.asarray(image.convert("HSV"), dtype=np.uint8)
    hue = hsv[:, :, 0]
    sat_raw = hsv[:, :, 1]
    val_raw = hsv[:, :, 2]
    gray_image = image.convert("L")
    gray = np.asarray(gray_image, dtype=np.uint8)
    edges = np.asarray(gray_image.filter(ImageFilter.FIND_EDGES), dtype=np.uint8)

    count = int(gray.size)
    brightness = gray.astype(np.float64) / 255.0
    saturation = sat_raw.astype(np.float64) / 255.0
    chromatic = (saturation >= 0.12) & (brightness >= 0.08) & (brightness <= 0.96)
    dark = brightness <= 0.22
    high_sat = float(np.count_nonzero((sat_raw >= 165) & (val_raw >= 60))) / count
    green_ratio = float(np.count_nonzero((hue >= 34) & (hue <= 112) & (sat_raw >= 42) & (val_raw >= 48))) / count
    blue_ratio = float(np.count_nonzero((hue >= 126) & (hue <= 202) & (sat_raw >= 42) & (val_raw >= 48))) / count
    edge_density = float(np.count_nonzero(edges >= 32)) / count
    chromatic_coverage = float(np.count_nonzero(chromatic)) / count
    mean_saturation = float(saturation.mean())
    brightness_sorted = np.sort(brightness.ravel())
    saturation_sorted = np.sort(saturation.ravel())
    p10_idx = min(round((count - 1) * 0.10), count - 1)
    p90_idx = min(round((count - 1) * 0.90), count - 1)
    brightness_p10 = float(brightness_sorted[p10_idx])
    brightness_p90 = float(brightness_sorted[p90_idx])
    saturation_p90 = float(saturation_sorted[p90_idx])
    low_contrast = brightness_p90 - brightness_p10
    aspect_ratio = max(original_width, original_height) / max(1, min(original_width, original_height))

    near_white = (val_raw >= 242) & (sat_raw <= 18)
    near_white_ratio = float(near_white.mean())
    bh = max(1, sample_height // 20)
    bw = max(1, sample_width // 20)
    border_mask = np.zeros_like(near_white, dtype=bool)
    border_mask[:bh, :] = True
    border_mask[-bh:, :] = True
    border_mask[:, :bw] = True
    border_mask[:, -bw:] = True
    border_white_ratio = float(near_white[border_mask].mean())
    isolated_sprites, largest_fg_ratio = _foreground_sprite_metrics(near_white)

    hue_chrom = (sat_raw >= 48) & (val_raw >= 48)
    hue_chrom_count = int(np.count_nonzero(hue_chrom))
    hue_entropy = 0.0
    active_hue_bins = 0
    green_of_chrom = 0.0
    if hue_chrom_count > 0:
        h_vals = hue[hue_chrom]
        bin_idx = np.clip((h_vals.astype(np.int32) * 12) // 256, 0, 11)
        bin_counts = np.bincount(bin_idx, minlength=12)
        probs = bin_counts / hue_chrom_count
        hue_entropy = float(-sum(p * math.log2(p) for p in probs if p > 0.0))
        active_hue_bins = int(np.count_nonzero(probs >= 0.04))
        green_of_chrom = float(np.count_nonzero((h_vals >= 34) & (h_vals <= 112))) / hue_chrom_count
    non_landscape_hue = ((hue >= 195) & (hue <= 248)) | (hue <= 14) | (hue >= 249)
    vivid_non_landscape_ratio = float(np.count_nonzero(non_landscape_hue & (sat_raw >= 145) & (val_raw >= 70))) / count

    # Nightscape lighting glow, multi-photo grid collage, and perspective-photo cues
    glow_mask = (val_raw >= 210) & ((sat_raw <= 135) | (hue <= 42) | ((hue >= 115) & (hue <= 178)))
    nightscape_glow_ratio = float(np.count_nonzero(glow_mask)) / count
    pastel_green_ratio = float(np.count_nonzero((hue >= 34) & (hue <= 118) & (sat_raw >= 10) & (val_raw >= 50) & (val_raw <= 245))) / count
    pastel_blue_ratio = float(np.count_nonzero((hue >= 118) & (hue <= 200) & (sat_raw >= 10) & (val_raw >= 50) & (val_raw <= 245))) / count
    pastel_warm_ratio = float(np.count_nonzero((hue >= 6) & (hue <= 33) & (sat_raw >= 10) & (val_raw >= 50) & (val_raw <= 245))) / count
    pastel_chromatic_ratio = float(np.count_nonzero((sat_raw >= 10) & (val_raw >= 45) & (val_raw <= 245))) / count
    pastel_hue_family_count = int(pastel_green_ratio >= 0.02) + int(pastel_blue_ratio >= 0.02) + int(pastel_warm_ratio >= 0.02)
    row_white = np.mean((val_raw >= 235) & (sat_raw <= 20), axis=1)
    col_white = np.mean((val_raw >= 235) & (sat_raw <= 20), axis=0)
    grid_h_bands, h_pos = _count_interior_grid_bands(row_white)
    grid_v_bands, v_pos = _count_interior_grid_bands(col_white)
    grid_tile_std = 0.0
    if grid_h_bands >= 1 and grid_v_bands >= 1:
        r_cuts = [0] + [b[0] for b in h_pos] + [sample_height]
        c_cuts = [0] + [b[0] for b in v_pos] + [sample_width]
        tile_stds = []
        for ri in range(len(r_cuts) - 1):
            for ci in range(len(c_cuts) - 1):
                patch = gray[r_cuts[ri]:r_cuts[ri + 1], c_cuts[ci]:c_cuts[ci + 1]]
                if patch.size >= 64:
                    tile_stds.append(float(patch.std()))
        grid_tile_std = float(np.mean(tile_stds)) if tile_stds else 0.0

    gx = np.abs(np.diff(gray.astype(np.int16), axis=1))
    gy = np.abs(np.diff(gray.astype(np.int16), axis=0))
    flat_fill_ratio = float(np.mean((gx[:-1, :] <= 3) & (gy[:, :-1] <= 3))) if sample_height > 2 and sample_width > 2 else 0.0
    q_h = max(1, sample_height // 4)
    t_h = max(1, sample_height // 3)
    top_quarter_brightness = float(gray[:q_h, :].mean()) / 255.0
    bottom_quarter_brightness = float(gray[-q_h:, :].mean()) / 255.0
    top_sky_blue_ratio = float(
        np.mean((hue[:t_h, :] >= 125) & (hue[:t_h, :] <= 178) & (sat_raw[:t_h, :] >= 30) & (val_raw[:t_h, :] >= 140))
    )
    top_overcast_sky_ratio = float(np.mean((val_raw[:q_h, :] >= 200) & (sat_raw[:q_h, :] <= 45)))
    bottom_bright_neutral_ratio = float(np.mean((val_raw[-q_h:, :] >= 200) & (sat_raw[-q_h:, :] <= 45)))

    # Active-canvas crop to avoid white/black page margins diluting color ratios
    ac0, ar0, ac1, ar1 = _active_canvas_bbox(hsv, near_white, dark)
    active_area_ratio = float((ac1 - ac0) * (ar1 - ar0)) / max(1, count)
    a_hue = hue[ar0:ar1, ac0:ac1]
    a_sat = sat_raw[ar0:ar1, ac0:ac1]
    a_val = val_raw[ar0:ar1, ac0:ac1]
    a_cnt = max(1, int(a_hue.size))
    a_bright = brightness[ar0:ar1, ac0:ac1]
    a_sat_f = saturation[ar0:ar1, ac0:ac1]
    active_canvas = {
        "bbox_sample_px": [ac0, ar0, ac1, ar1],
        "area_ratio": round(active_area_ratio, 4),
        "mean_saturation": round(float(a_sat_f.mean()), 4),
        "chromatic_coverage": round(
            float(np.count_nonzero((a_sat_f >= 0.12) & (a_bright >= 0.08) & (a_bright <= 0.96))) / a_cnt, 4
        ),
        "green_pixel_ratio": round(
            float(np.count_nonzero((a_hue >= 34) & (a_hue <= 112) & (a_sat >= 42) & (a_val >= 48))) / a_cnt, 4
        ),
        "blue_pixel_ratio": round(
            float(np.count_nonzero((a_hue >= 126) & (a_hue <= 202) & (a_sat >= 42) & (a_val >= 48))) / a_cnt, 4
        ),
    }

    features = {
        "width": original_width,
        "height": original_height,
        "is_animated_image": is_animated_image,
        "frame_count": frame_count,
        "sample_width": sample_width,
        "sample_height": sample_height,
        "aspect_ratio": round(aspect_ratio, 3),
        "mean_saturation": round(mean_saturation, 4),
        "saturation_p90": round(saturation_p90, 4),
        "high_saturation_ratio": round(high_sat, 4),
        "chromatic_coverage": round(chromatic_coverage, 4),
        "green_pixel_ratio": round(green_ratio, 4),
        "blue_pixel_ratio": round(blue_ratio, 4),
        "dark_pixel_ratio": round(float(np.count_nonzero(dark)) / count, 4),
        "white_pixel_ratio": round(float(np.count_nonzero(brightness >= 0.985)) / count, 4),
        "near_white_ratio": round(near_white_ratio, 4),
        "border_white_ratio": round(border_white_ratio, 4),
        "isolated_sprite_component_count": isolated_sprites,
        "largest_foreground_ratio": round(largest_fg_ratio, 4),
        "green_share_of_chromatic": round(green_of_chrom, 4),
        "hue_entropy_bits": round(hue_entropy, 4),
        "active_hue_bin_count": active_hue_bins,
        "vivid_non_landscape_hue_ratio": round(vivid_non_landscape_ratio, 4),
        "brightness_p10": round(brightness_p10, 4),
        "brightness_p90": round(brightness_p90, 4),
        "luminance_spread_p10_p90": round(low_contrast, 4),
        "edge_density": round(edge_density, 4),
        "nightscape_glow_ratio": round(nightscape_glow_ratio, 4),
        "pastel_green_ratio": round(pastel_green_ratio, 4),
        "pastel_blue_ratio": round(pastel_blue_ratio, 4),
        "pastel_warm_ratio": round(pastel_warm_ratio, 4),
        "pastel_chromatic_ratio": round(pastel_chromatic_ratio, 4),
        "pastel_hue_family_count": pastel_hue_family_count,
        "grid_h_band_count": grid_h_bands,
        "grid_v_band_count": grid_v_bands,
        "grid_tile_mean_std": round(grid_tile_std, 2),
        "flat_fill_ratio": round(flat_fill_ratio, 4),
        "top_quarter_brightness": round(top_quarter_brightness, 4),
        "bottom_quarter_brightness": round(bottom_quarter_brightness, 4),
        "top_sky_blue_ratio": round(top_sky_blue_ratio, 4),
        "top_overcast_sky_ratio": round(top_overcast_sky_ratio, 4),
        "bottom_bright_neutral_ratio": round(bottom_bright_neutral_ratio, 4),
        "active_canvas": active_canvas,
        "dhash_hex": f"{dhash_value:016x}",
        "center_dhash_hex": f"{center_dhash_value:016x}",
    }
    return features, thumb128


def image_features(path: Path) -> dict:
    features, _ = _extract_features_and_thumb(path)
    return features


def collect_candidates(project_root: Path) -> list[dict]:
    candidates = []
    figure_root = project_root / "分析成果" / "mooool案例库" / "verified-figures"
    manifest_path = figure_root / "source-manifest.json"
    if manifest_path.is_file():
        catalog_path = figure_root.parent / "catalog.json"
        catalog_records = {
            record["id"]: record
            for record in read_json(catalog_path).get("records", [])
        } if catalog_path.is_file() else {}
        for figure in read_json(manifest_path).get("figures", []):
            article = catalog_records.get(figure["case_id"], {})
            indexed_figure = any(
                normalized_figure_path(reference.get("image_url"))
                == normalized_figure_path(figure.get("figure_url"))
                and " ".join(reference.get("caption", "").split())
                == " ".join(figure.get("drawing_caption", "").split())
                for reference in article.get("drawing_references", [])
            )
            source_verified = bool(
                article
                and article.get("page_sha256") == figure.get("article_page_sha256")
                and indexed_figure
            )
            candidates.append({
                "key": f"web:{figure['case_id']}",
                "source_type": "published_figure",
                "title": figure.get("title", ""),
                "caption": figure.get("drawing_caption", ""),
                "source_url": figure.get("article_url"),
                "image_url": figure.get("figure_url"),
                "image_sha256": figure.get("figure_sha256"),
                "source_verified": source_verified,
                "path": project_root / (figure.get("figure_file") or figure["file"]),
            })

    for inventory_path in sorted((project_root / "分析成果").glob("*/inventory.json")):
        inventory = read_json(inventory_path)
        image_path = inventory_path.parent / "composite.jpg"
        if not image_path.is_file():
            continue
        candidates.append({
            "key": f"psd:{inventory['source_sha256']}",
            "source_type": "psd_composite",
            "title": inventory_path.parent.name,
            "caption": "",
            "source_url": inventory.get("source"),
            "image_url": None,
            "image_sha256": None,
            "source_verified": True,
            "path": image_path,
        })

    library = Path(__file__).resolve().parents[1] / "assets" / "plan-library" / "catalog.json"
    for board in read_json(library).get("boards", []) if library.is_file() else ():
        preview = project_root / board["preview"]
        source = project_root / board["source"]
        if source.is_file() and preview.is_file():
            with source.open("rb") as stream:
                verified = hashlib.file_digest(stream, "sha256").hexdigest() == board["source_sha256"]
            candidates.append(dict(key="sheet:"+board["source_sha256"], source_type="plant_asset_sheet",
                                   title=source.stem, caption="树冠与材质的比例图板",
                                   source_url=str(source.resolve()), image_url=None, source_verified=verified,
                                   image_sha256=board["preview_sha256"], path=preview))

    for image_path in sorted(figure_root.parent.glob("review_*.jpg")):
        candidates.append({
            "key": f"review:{image_path.name}",
            "source_type": "unlinked_review_image",
            "title": image_path.stem,
            "caption": "",
            "source_url": None,
            "image_url": None,
            "image_sha256": None,
            "source_verified": False,
            "path": image_path,
        })

    return candidates


def detect_duplicates(prepared: list[dict]) -> dict[str, dict]:
    ordered = sorted(
        prepared,
        key=lambda item: (
            SOURCE_PRIORITY.get(item["candidate"].get("source_type", ""), 99),
            0 if item["candidate"].get("source_verified") else 1,
            item["candidate"]["key"],
        ),
    )
    duplicates: dict[str, dict] = {}
    canonical: list[dict] = []
    for entry in ordered:
        key = entry["candidate"]["key"]
        sha = entry["actual_sha256"]
        dhash_int = int(entry["features"]["dhash_hex"], 16)
        center_dhash_int = int(entry["features"].get("center_dhash_hex", entry["features"]["dhash_hex"]), 16)
        matched = None
        for existing in canonical:
            if existing["actual_sha256"] == sha:
                matched = {
                    "duplicate_of": existing["candidate"]["key"],
                    "method": "exact_sha256",
                    "dhash_hamming": 0,
                    "rgb_mae_0_255": 0.0,
                }
                break
            existing_dhash = int(existing["features"]["dhash_hex"], 16)
            existing_center = int(existing["features"].get("center_dhash_hex", existing["features"]["dhash_hex"]), 16)
            dist = hamming_distance(dhash_int, existing_dhash)
            center_dist = hamming_distance(center_dhash_int, existing_center)
            if dist <= 12 or center_dist <= 6:
                mae = resized_rgb_mae(
                    entry["candidate"]["path"],
                    existing["candidate"]["path"],
                    thumb_a=entry.get("thumb128"),
                    thumb_b=existing.get("thumb128"),
                )
                if dist <= 4 or mae <= 6.0 or (center_dist <= 4 and mae <= 10.0):
                    matched = {
                        "duplicate_of": existing["candidate"]["key"],
                        "method": "perceptual_dhash_and_mae",
                        "dhash_hamming": dist,
                        "center_dhash_hamming": center_dist,
                        "rgb_mae_0_255": round(mae, 3),
                    }
                    break
        if matched is not None:
            duplicates[key] = matched
        else:
            canonical.append(entry)
    return duplicates


def audit_candidate(
    candidate: dict,
    labels: dict,
    *,
    prepared_sha256: str | None = None,
    prepared_features: dict | None = None,
    auto_duplicate: dict | None = None,
) -> dict:
    image_path = candidate["path"]
    actual_sha256 = prepared_sha256 or hashlib.sha256(image_path.read_bytes()).hexdigest()
    features = prepared_features or image_features(image_path)
    label = labels.get(candidate["key"], {})
    cohort = label.get("cohort", "unreviewed")
    visual_review = label.get("visual_review", "pending")
    source_verified = candidate.get("source_verified", False)
    reasons = []
    flags = []

    if candidate["image_sha256"] and candidate["image_sha256"] != actual_sha256:
        flags.append("published_image_hash_mismatch")
    if label.get("reviewed_image_sha256") and label["reviewed_image_sha256"] != actual_sha256:
        flags.append("reviewed_label_image_hash_mismatch")
    if has_non_plan_metadata(candidate):
        flags.append("non_plan_caption_or_filename")
    if auto_duplicate is not None:
        flags.append("auto_detected_duplicate")
    if features["width"] < 700 or features["height"] < 500:
        flags.append("low_resolution_for_style_study")
    if features.get("is_animated_image"):
        flags.append("animated_gif_not_static_plan")
    is_pale_pastel_multi_hue = (
        features.get("pastel_hue_family_count", 0) >= 3
        and features.get("pastel_chromatic_ratio", 0.0) >= 0.08
    )
    if features["mean_saturation"] < 0.025 and features["chromatic_coverage"] < 0.035 and not is_pale_pastel_multi_hue:
        flags.append("near_monochrome")
    is_dark_nightscape_candidate = (
        features["dark_pixel_ratio"] >= 0.32
        and 0.015 <= features.get("nightscape_glow_ratio", 0.0) <= 0.25
        and features["edge_density"] >= 0.14
        and features["luminance_spread_p10_p90"] >= 0.30
        and features["green_pixel_ratio"] < 0.08
        and features["chromatic_coverage"] < 0.25
    )
    if is_dark_nightscape_candidate:
        flags.append("dark_nightscape_lighting_candidate")
    elif features["dark_pixel_ratio"] >= 0.35 and features["chromatic_coverage"] < 0.12:
        flags.append("dark_context_may_reduce_plan_legibility")
    if features["luminance_spread_p10_p90"] < 0.16 and features["edge_density"] < 0.08:
        flags.append("low_global_contrast_and_sparse_edges")
    if features["white_pixel_ratio"] >= 0.75 and features["chromatic_coverage"] < 0.08:
        flags.append("mostly_white_with_limited_color_information")
    if (
        features["mean_saturation"] < 0.03
        and features["chromatic_coverage"] < 0.05
        and features["luminance_spread_p10_p90"] < 0.12
        and features["edge_density"] < 0.08
    ):
        flags.append("very_low_render_legibility")
    if features["high_saturation_ratio"] >= 0.08 or (
        features["mean_saturation"] >= 0.30 and features["high_saturation_ratio"] >= 0.05
    ):
        flags.append("oversaturated_or_garish_color_risk")
    if (
        features["chromatic_coverage"] < 0.08
        and (features["green_pixel_ratio"] + features["blue_pixel_ratio"]) < 0.03
        and features["luminance_spread_p10_p90"] >= 0.50
    ):
        flags.append("low_landscape_color_dominance")
    if features["aspect_ratio"] >= 3.2:
        flags.append("extreme_aspect_ratio")
    if (
        features.get("near_white_ratio", 0.0) >= 0.45
        and features.get("border_white_ratio", 0.0) >= 0.85
        and features.get("isolated_sprite_component_count", 0) >= 8
        and features.get("largest_foreground_ratio", 1.0) <= 0.18
        and features.get("chromatic_coverage", 0.0) >= 0.10
    ):
        flags.append("visual_plant_or_asset_sheet")
    if (
        features.get("grid_h_band_count", 0) >= 1
        and features.get("grid_v_band_count", 0) >= 1
        and features.get("grid_tile_mean_std", 0.0) >= 24.0
    ):
        flags.append("multi_photo_grid_collage")
    if (
        features.get("near_white_ratio", 1.0) <= 0.18
        and features.get("border_white_ratio", 1.0) <= 0.40
        and features.get("flat_fill_ratio", 1.0) <= 0.28
        and features.get("chromatic_coverage", 0.0) >= 0.12
        and (
            features.get("top_sky_blue_ratio", 0.0) >= 0.18
            or (
                features.get("top_overcast_sky_ratio", 0.0) >= 0.35
                and features.get("bottom_bright_neutral_ratio", 1.0) <= 0.12
            )
            or (
                features.get("top_quarter_brightness", 0.0) - features.get("bottom_quarter_brightness", 0.0) >= 0.28
                and features.get("top_quarter_brightness", 0.0) >= 0.62
            )
        )
    ):
        flags.append("photo_or_perspective_not_plan")
    if (
        (
            features.get("hue_entropy_bits", 0.0) >= 2.75
            and features.get("active_hue_bin_count", 0) >= 7
            and features.get("chromatic_coverage", 0.0) >= 0.25
            and features.get("mean_saturation", 0.0) >= 0.16
        )
        or (
            features.get("vivid_non_landscape_hue_ratio", 0.0) >= 0.08
            and features.get("chromatic_coverage", 0.0) >= 0.20
        )
        or (
            features.get("high_saturation_ratio", 0.0) >= 0.18
            and features.get("mean_saturation", 0.0) >= 0.35
        )
    ):
        flags.append("multi_hue_clutter_or_garish_palette")

    duplicate_of = label.get("duplicate_of") or (
        auto_duplicate["duplicate_of"] if auto_duplicate is not None else None
    )
    if duplicate_of:
        disposition = "duplicate_reference_copy"
        reasons.append(f"与已登记样本 {duplicate_of} 重复，避免重复计入训练")
    elif "very_low_render_legibility" in flags:
        disposition = "exclude_from_style_training"
        reasons.append("整体色彩信息和明暗边界均过弱，不适合作为风格示范图")
    elif "low_resolution_for_style_study" in flags:
        disposition = "exclude_from_style_training"
        reasons.append("分辨率低于风格学习门槛，细节纹理无法可靠复用")
    elif "animated_gif_not_static_plan" in flags:
        disposition = "exclude_from_style_training"
        reasons.append("动态多帧图(GIF/动图)存在跨帧切换与调色板抖动，不作为静态彩平风格主样")
    elif "multi_photo_grid_collage" in flags:
        disposition = "exclude_from_plan_training"
        reasons.append("检测到多格实景/施工过程照片拼板，自动移出彩平训练集")
    elif "photo_or_perspective_not_plan" in flags:
        disposition = "exclude_from_plan_training"
        reasons.append("检测到天空/远景透视实景照片（非正射平面基底），自动移出彩平训练集")
    elif cohort == "non_plan_asset" and visual_review == "reviewed":
        disposition = "exclude_from_plan_training"
        reasons.append("植物素材或非总平对象，不作为彩平训练样本")
    elif cohort == "unreviewed" and (
        "non_plan_caption_or_filename" in flags or "visual_plant_or_asset_sheet" in flags
    ):
        disposition = "exclude_from_plan_training"
        if "visual_plant_or_asset_sheet" in flags:
            reasons.append("纯视觉检测到白底离散素材拼板（缺少连续场地基底），自动移出彩平主训练集")
        else:
            reasons.append("文件名或图注指向非总平素材或剖立轴测图，自动移出彩平主训练集")
    elif cohort == "unreviewed" and "near_monochrome" in flags:
        disposition = "exclude_from_style_training"
        reasons.append("自动检测到灰度或极低彩色覆盖，未通过彩平风格训练初筛")
    elif cohort == "unreviewed" and "dark_context_may_reduce_plan_legibility" in flags:
        disposition = "exclude_from_style_training"
        reasons.append("大面积暗底且彩色信息偏低，图面可读性不足，自动移出风格训练")
    elif cohort == "unreviewed" and "multi_hue_clutter_or_garish_palette" in flags:
        disposition = "exclude_from_style_training"
        reasons.append("自动检测到多色相杂乱或高饱和刺眼配色，风格稳定性不足，自动移出风格训练")
    elif cohort == "primary_full_plan" and (
        "near_monochrome" in flags
        or "visual_plant_or_asset_sheet" in flags
        or "multi_hue_clutter_or_garish_palette" in flags
    ):
        disposition = "hold_for_manual_review"
        reasons.append("自动视觉筛查结果与全场彩平标签冲突，需重新核对原图与使用目标")
    elif cohort == "primary_full_plan" and visual_review != "reviewed":
        disposition = "hold_for_manual_review"
        reasons.append("全场风格用途尚未完成目视核对")
    elif cohort in ("primary_full_plan", "detail_plan") and not source_verified:
        disposition = "visual_candidate_source_unverified"
        reasons.append("已记录图面用途，原文、图像和署名关系仍待核对")
    elif cohort == "primary_full_plan" and candidate.get("source_type") == "psd_composite":
        disposition = "psd_technique_reference"
        reasons.append("本地完整 PSD 彩平归入铺装与植物技法参考层，不占 Mooool 主风格训练位")
    elif cohort == "primary_full_plan":
        disposition = "primary_training_candidate"
        reasons.append("目视核对为已验证来源的 Mooool 全场彩平主训练样本")
    elif visual_review == "reviewed" and (cohort == "monochrome_plan" or "near_monochrome" in flags):
        disposition = "monochrome_reference_only"
        reasons.append("线稿/近单色图面统一归入灰度表达参考，不进入彩色风格样本")
    elif cohort == "detail_plan" and visual_review == "reviewed":
        disposition = "detail_reference_only"
        reasons.append("局部或细部平面，单列学习，避免代表全场彩平")
    else:
        disposition = "hold_for_manual_review"
        reasons.append("来源或用途尚未完成关联与目视确认")

    if "oversaturated_or_garish_color_risk" in flags:
        reasons.append("高饱和像素占比偏高，存在配色生硬或过艳风险，纳入风格训练前需重点复核")
    if "low_landscape_color_dominance" in flags:
        reasons.append("高对比建筑体量或深色屋面占主导而绿蓝景观色偏少，需确认是否适合景观风格训练")
    if "published_image_hash_mismatch" in flags:
        disposition = "hold_for_manual_review"
        reasons.append("本地图像哈希与来源清单不一致")
    if "reviewed_label_image_hash_mismatch" in flags:
        disposition = "hold_for_manual_review"
        reasons.append("图像哈希已变化，旧的目视审阅标签需要复核")

    if duplicate_of or any(flag in AUTO_EXCLUDE_FLAGS for flag in flags):
        auto_screen_verdict = "auto_exclude"
    elif any(flag in REVIEW_WARNING_FLAGS for flag in flags):
        auto_screen_verdict = "flag_for_review"
    else:
        auto_screen_verdict = "pass_visual_checks"

    tier_map = {
        "primary_training_candidate": "mooool_primary_style",
        "psd_technique_reference": "local_psd_technique_reference",
        "detail_reference_only": "detail_reference",
        "monochrome_reference_only": "monochrome_reference",
        "visual_candidate_source_unverified": "source_unverified_candidate",
        "duplicate_reference_copy": "duplicate",
        "exclude_from_style_training": "excluded_style",
        "exclude_from_plan_training": "excluded_non_plan",
        "hold_for_manual_review": "manual_review",
    }
    training_tier = tier_map.get(disposition, "other")
    technique_reference_eligible = (
        candidate.get("source_type") == "psd_composite"
        and disposition in ("psd_technique_reference", "detail_reference_only")
    )

    result = {key: value for key, value in candidate.items() if key != "path"}
    result.update({
        "image_path": str(image_path.resolve()),
        "image_sha256_actual": actual_sha256,
        "visual_review": visual_review,
        "cohort": cohort,
        "disposition": disposition,
        "training_tier": training_tier,
        "auto_screen_verdict": auto_screen_verdict,
        "training_eligible": disposition == "primary_training_candidate",
        "technique_reference_eligible": technique_reference_eligible,
        "source_verified": source_verified,
        "duplicate_of": duplicate_of,
        "duplicate_detection": auto_duplicate,
        "reasons": reasons,
        "quality_flags": flags,
        "observed_notes": label.get("observed_notes", []),
        "features": features,
    })
    return result


def _prepare_candidate_entry(candidate: dict) -> dict:
    raw_sha = hashlib.sha256(candidate["path"].read_bytes()).hexdigest()
    feats, thumb128 = _extract_features_and_thumb(candidate["path"])
    return {
        "candidate": candidate,
        "actual_sha256": raw_sha,
        "features": feats,
        "thumb128": thumb128,
    }


def audit_training_set(project_root: Path, labels_path: Path, *, checked_at: str | None = None) -> dict:
    started = time.perf_counter()
    labels = read_json(labels_path).get("items", {}) if labels_path.is_file() else {}
    candidates = collect_candidates(project_root)
    if len(candidates) > 4:
        with ThreadPoolExecutor(max_workers=4) as pool:
            prepared = list(pool.map(_prepare_candidate_entry, candidates))
    else:
        prepared = [_prepare_candidate_entry(candidate) for candidate in candidates]
    duplicates = detect_duplicates(prepared)
    rows = [
        audit_candidate(
            entry["candidate"],
            labels,
            prepared_sha256=entry["actual_sha256"],
            prepared_features=entry["features"],
            auto_duplicate=duplicates.get(entry["candidate"]["key"]),
        )
        for entry in prepared
    ]
    by_disposition = {}
    by_verdict = {}
    by_flag = {}
    for row in rows:
        by_disposition[row["disposition"]] = by_disposition.get(row["disposition"], 0) + 1
        by_verdict[row["auto_screen_verdict"]] = by_verdict.get(row["auto_screen_verdict"], 0) + 1
        for flag in row["quality_flags"]:
            by_flag[flag] = by_flag.get(flag, 0) + 1
    return {
        "schema_version": 2,
        "checked_at": checked_at or date.today().isoformat(),
        "project_root": str(project_root.resolve()),
        "candidate_count": len(rows),
        "disposition_counts": by_disposition,
        "auto_screen_verdict_counts": by_verdict,
        "quality_flag_counts": by_flag,
        "reviewed_item_count": sum(row["visual_review"] == "reviewed" for row in rows),
        "training_eligible_count": sum(row["training_eligible"] for row in rows),
        "psd_technique_reference_count": sum(row["technique_reference_eligible"] for row in rows),
        "manual_review_count": sum(row["disposition"] == "hold_for_manual_review" for row in rows),
        "elapsed_seconds": round(time.perf_counter() - started, 4),
        "method": {
            "image_sample_limit": [320, 320],
            "primary_cohort_source": str(labels_path.resolve()),
            "rule_scope": "palette, contrast, saturation clipping, perceptual duplicate and metadata triage; preserves deliberately pale styles and separates visual risk flags from aesthetic judgment",
            "training_tier_policy": "Mooool verified full plans enter primary_training_candidate; local full PSD plans enter psd_technique_reference for paving and planting technique guidance",
            "near_monochrome_threshold": {
                "mean_saturation_below": 0.025,
                "chromatic_coverage_below": 0.035,
            },
            "very_low_render_legibility_threshold": {
                "mean_saturation_below": 0.03,
                "chromatic_coverage_below": 0.05,
                "luminance_spread_p10_p90_below": 0.12,
                "edge_density_below": 0.08,
            },
            "oversaturated_color_risk_threshold": {
                "high_saturation_ratio_at_least": 0.08,
                "or_mean_saturation_at_least": 0.30,
                "with_high_saturation_ratio_at_least": 0.05,
            },
            "low_landscape_color_dominance_threshold": {
                "chromatic_coverage_below": 0.08,
                "green_plus_blue_below": 0.03,
                "luminance_spread_at_least": 0.50,
            },
            "visual_plant_or_asset_sheet_threshold": {
                "near_white_ratio_at_least": 0.45,
                "border_white_ratio_at_least": 0.85,
                "isolated_sprite_component_count_at_least": 8,
                "largest_foreground_ratio_at_most": 0.18,
                "chromatic_coverage_at_least": 0.10,
            },
            "multi_hue_clutter_or_garish_palette_threshold": {
                "hue_entropy_bits_at_least": 2.75,
                "active_hue_bin_count_at_least": 7,
                "chromatic_coverage_at_least": 0.25,
                "mean_saturation_at_least": 0.16,
                "or_vivid_non_landscape_hue_ratio_at_least": 0.08,
                "or_high_saturation_ratio_at_least": 0.18,
            },
            "animated_gif_not_static_plan_threshold": {
                "is_animated_image": True,
                "frame_count_greater_than": 1,
            },
            "dark_nightscape_lighting_exemption": {
                "dark_pixel_ratio_at_least": 0.32,
                "nightscape_glow_ratio_range": [0.015, 0.25],
                "edge_density_at_least": 0.14,
                "luminance_spread_at_least": 0.30,
            },
            "multi_photo_grid_collage_threshold": {
                "grid_h_band_count_at_least": 1,
                "grid_v_band_count_at_least": 1,
                "grid_tile_mean_std_at_least": 24.0,
            },
            "photo_or_perspective_not_plan_threshold": {
                "near_white_ratio_at_most": 0.18,
                "border_white_ratio_at_most": 0.40,
                "flat_fill_ratio_at_most": 0.28,
                "top_sky_or_horizon_gradient": True,
            },
            "duplicate_detection": {
                "exact_sha256": True,
                "dhash_hamming_max": 12,
                "center_dhash_crop_fraction": 0.70,
                "resized_rgb_mae_max": 6.0,
                "cached_thumb128": True,
            },
        },
        "items": rows,
    }


def _load_ui_font(size: int) -> ImageFont.ImageFont:
    candidates = [
        Path(r"C:\Windows\Fonts\msyh.ttc"),
        Path(r"C:\Windows\Fonts\simhei.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
    ]
    for font_path in candidates:
        if font_path.is_file():
            try:
                return ImageFont.truetype(str(font_path), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def render_contact_sheet(report: dict, output_path: Path, *, cols: int = 5) -> Path:
    items = report.get("items", [])
    cols = max(1, cols)
    cell_w, cell_h = 400, 320
    thumb_w, thumb_h = 376, 210
    pad = 16
    header_h = 66
    rows = max(1, math.ceil(len(items) / cols))
    sheet_w = pad + cols * (cell_w + pad)
    sheet_h = header_h + pad + rows * (cell_h + pad)
    canvas = Image.new("RGB", (sheet_w, sheet_h), (244, 245, 242))
    draw = ImageDraw.Draw(canvas)
    font_title = _load_ui_font(22)
    font_sub = _load_ui_font(14)
    font_card = _load_ui_font(13)
    font_small = _load_ui_font(12)

    header_text = (
        f"Landscape Plan Training Audit Contact Sheet ({report.get('checked_at', '')})  |  "
        f"Total={report.get('candidate_count', 0)}  "
        f"Primary={report.get('training_eligible_count', 0)}  "
        f"ManualReview={report.get('manual_review_count', 0)}"
    )
    draw.rectangle((0, 0, sheet_w, header_h), fill=(36, 56, 48))
    draw.text((pad, 14), header_text, fill=(247, 248, 245), font=font_title)
    draw.text(
        (pad, 43),
        "Green=Mooool primary  Teal=PSD technique ref  Blue=detail ref  Gray=monochrome  Orange=review/unverified  Red=excluded/duplicate",
        fill=(210, 222, 214),
        font=font_sub,
    )

    palette = {
        "primary_training_candidate": (46, 125, 79),
        "psd_technique_reference": (38, 128, 122),
        "detail_reference_only": (52, 114, 158),
        "monochrome_reference_only": (118, 124, 122),
        "visual_candidate_source_unverified": (196, 134, 38),
        "hold_for_manual_review": (205, 112, 34),
        "duplicate_reference_copy": (168, 66, 66),
        "exclude_from_style_training": (182, 54, 54),
        "exclude_from_plan_training": (150, 48, 48),
    }

    for idx, item in enumerate(items):
        row = idx // cols
        col = idx % cols
        x0 = pad + col * (cell_w + pad)
        y0 = header_h + pad + row * (cell_h + pad)
        x1, y1 = x0 + cell_w, y0 + cell_h
        disp = item.get("disposition", "unknown")
        banner_color = palette.get(disp, (90, 90, 90))
        draw.rectangle((x0, y0, x1, y1), fill=(255, 255, 255), outline=(212, 216, 210), width=1)
        draw.rectangle((x0, y0, x1, y0 + 26), fill=banner_color)
        short_key = item.get("key", "")
        if len(short_key) > 34:
            short_key = short_key[:31] + "..."
        draw.text((x0 + 8, y0 + 5), f"{idx + 1:02d}. {short_key}", fill=(255, 255, 255), font=font_card)

        img_path = Path(item["image_path"])
        thumb_box_x = x0 + (cell_w - thumb_w) // 2
        thumb_box_y = y0 + 32
        draw.rectangle(
            (thumb_box_x, thumb_box_y, thumb_box_x + thumb_w, thumb_box_y + thumb_h),
            fill=(238, 240, 236),
            outline=(224, 226, 222),
        )
        if img_path.is_file():
            try:
                thumb = open_normalized_rgb(img_path)
                thumb.thumbnail((thumb_w - 4, thumb_h - 4), Image.Resampling.LANCZOS)
                px = thumb_box_x + (thumb_w - thumb.width) // 2
                py = thumb_box_y + (thumb_h - thumb.height) // 2
                canvas.paste(thumb, (px, py))
            except Exception:
                draw.text((thumb_box_x + 12, thumb_box_y + 90), "IMAGE LOAD ERROR", fill=(180, 40, 40), font=font_card)

        title = (item.get("title") or "").strip()
        if len(title) > 26:
            title = title[:25] + "…"
        flags = ", ".join(item.get("quality_flags", [])[:2]) or "clean"
        if len(flags) > 46:
            flags = flags[:45] + "…"
        draw.text((x0 + 10, y0 + 248), title, fill=(32, 42, 38), font=font_card)
        draw.text((x0 + 10, y0 + 270), f"{disp} [{item.get('cohort', '')}]", fill=banner_color, font=font_small)
        draw.text((x0 + 10, y0 + 292), f"flags: {flags}", fill=(95, 102, 98), font=font_small)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, quality=88)
    return output_path


def main() -> None:
    configure_utf8_stdio()
    default_root = Path(__file__).parents[2]
    default_output = default_root / "验证结果" / "彩平训练集质量排查" / "quality-audit.json"
    default_labels = default_root / "验证结果" / "彩平训练集质量排查" / "review-labels.json"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_root)
    parser.add_argument("--labels", type=Path, default=default_labels)
    parser.add_argument("--output", type=Path, default=default_output)
    parser.add_argument("--contact-sheet", type=Path, default=None)
    args = parser.parse_args()

    report = audit_training_set(args.root, args.labels)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    contact_sheet_path = None
    if args.contact_sheet is not None:
        contact_sheet_path = str(render_contact_sheet(report, args.contact_sheet).resolve())
    print(json.dumps({
        "candidate_count": report["candidate_count"],
        "disposition_counts": report["disposition_counts"],
        "quality_flag_counts": report["quality_flag_counts"],
        "reviewed_item_count": report["reviewed_item_count"],
        "training_eligible_count": report["training_eligible_count"],
        "manual_review_count": report["manual_review_count"],
        "elapsed_seconds": report["elapsed_seconds"],
        "output": str(args.output.resolve()),
        "contact_sheet": contact_sheet_path,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

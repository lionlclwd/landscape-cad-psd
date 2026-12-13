"""Deterministic local board patching, single-region replacement, text reflow, and asset cutout.

Fuses the deterministic engineering workflow from kangarooking/design-skills (blindbox-ip-sheet)
into landscape-cad-psd so a single inset, tree symbol, title, or legend block can be repaired on an
approved exported board without disturbing adjacent pixels or re-running the full render.

Box coordinates always use X0 Y0 X1 Y1 (left, top, right, bottom).
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from _io_utils import configure_utf8_stdio
from aesthetic_system import contrast_ratio, normalize_hex, rgb_to_hex, select_accessible_ink

FONT_CANDIDATES_CN = [
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]
FONT_CANDIDATES_CN_BOLD = [
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]
FONT_CANDIDATES_LATIN = [
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def validate_box(box: tuple[int, int, int, int], size: tuple[int, int]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = (int(v) for v in box)
    w, h = size
    if not (0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h):
        raise ValueError(
            f"Invalid box (X0 Y0 X1 Y1)={box} for image size {size}. Ensure 0 <= X0 < X1 <= W and 0 <= Y0 < Y1 <= H."
        )
    return (x0, y0, x1, y1)


def load_font(size: int, kind: str = "cn", explicit: str | None = None):
    if explicit:
        return ImageFont.truetype(explicit, size)
    pool = {
        "cn": FONT_CANDIDATES_CN,
        "cn-bold": FONT_CANDIDATES_CN_BOLD,
        "latin": FONT_CANDIDATES_LATIN,
    }[kind]
    for path in pool:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def sample_row_colors(
    img: Image.Image,
    box: tuple[int, int, int, int],
    strip: int = 20,
    warm_tol: int | None = None,
) -> dict[int, tuple[int, int, int]]:
    """Sample per-row background colors strictly from narrow left/right strips adjacent to box."""
    x0, y0, x1, y1 = validate_box(box, img.size)
    rgb = img.convert("RGB")
    w, _ = rgb.size
    arr = np.asarray(rgb, dtype=np.int16)
    lx0, lx1 = max(0, x0 - strip), max(0, x0 - 1)
    rx0, rx1 = min(w, x1 + 1), min(w, x1 + strip)
    fallback_x = min(w - 3, max(2, int(w * 0.96)))

    rows: dict[int, tuple[int, int, int]] = {}
    for y in range(y0, y1):
        chunks = []
        if lx1 > lx0:
            chunks.append(arr[y, lx0:lx1])
        if rx1 > rx0:
            chunks.append(arr[y, rx0:rx1])
        if chunks:
            vals = np.concatenate(chunks, axis=0)
        else:
            vals = arr[y, fallback_x : fallback_x + 1]

        if warm_tol is not None:
            keep = (vals[:, 0] - vals[:, 2]) <= warm_tol
            clean = vals[keep]
        else:
            # Exclude foreground outliers far from row-strip median while preserving subtle gradients.
            med = np.median(vals, axis=0)
            dist = np.linalg.norm(vals - med, axis=1)
            clean = vals[dist <= 28.0]
        if len(clean) == 0:
            clean = arr[y, fallback_x : fallback_x + 1]
        med_rgb = np.median(clean, axis=0)
        rows[y] = (int(round(med_rgb[0])), int(round(med_rgb[1])), int(round(med_rgb[2])))
    return rows


def patch_region(
    img: Image.Image,
    box: tuple[int, int, int, int],
    rows: dict[int, tuple[int, int, int]] | None = None,
    feather: int = 7,
    strip: int = 20,
    warm_tol: int | None = None,
) -> Image.Image:
    """Cover box with a per-row background gradient feathered strictly inside box."""
    x0, y0, x1, y1 = validate_box(box, img.size)
    bw, bh = x1 - x0, y1 - y0
    if rows is None:
        rows = sample_row_colors(img, (x0, y0, x1, y1), strip=strip, warm_tol=warm_tol)
    layer = Image.new("RGB", (bw, bh))
    draw = ImageDraw.Draw(layer)
    for y in range(y0, y1):
        draw.line([(0, y - y0), (bw - 1, y - y0)], fill=rows[y])

    if feather <= 0 or min(bw, bh) <= 4:
        mask = Image.new("L", (bw, bh), 255)
    else:
        eff_feather = min(feather, max(1, min(bw, bh) // 4))
        mask = Image.new("L", (bw, bh), 0)
        md = ImageDraw.Draw(mask)
        inset = max(1, eff_feather // 2)
        md.rectangle([inset, inset, bw - inset - 1, bh - inset - 1], fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(eff_feather))
    img.paste(layer, (x0, y0), mask)
    return img


def measure_outside_box_delta(
    before: Image.Image,
    after: Image.Image,
    box: tuple[int, int, int, int],
) -> dict:
    """Verify pixels strictly outside box (X0 Y0 X1 Y1) are completely untouched."""
    x0, y0, x1, y1 = validate_box(box, before.size)
    a = np.asarray(before.convert("RGB"), dtype=np.int16)
    b = np.asarray(after.convert("RGB"), dtype=np.int16)
    diff = np.abs(a - b)
    diff[y0:y1, x0:x1, :] = 0
    changed_mask = np.any(diff > 0, axis=2)
    return {
        "outside_box_changed_pixels": int(np.sum(changed_mask)),
        "outside_box_max_channel_delta": int(diff.max()) if diff.size else 0,
        "adjacent_pixels_preserved": int(np.sum(changed_mask)) == 0,
    }


def _ramp(mask: Image.Image, lo: float, hi: float) -> Image.Image:
    if hi <= lo:
        hi = lo + 1.0
    scale = 255.0 / (hi - lo)
    lut = [max(0, min(255, int((i - lo) * scale))) for i in range(256)]
    return mask.point(lut)


def _estimate_border_bg(img: Image.Image) -> tuple[int, int, int]:
    arr = np.asarray(img.convert("RGB"), dtype=np.int16)
    border = np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]], axis=0)
    med = np.median(border, axis=0)
    return (int(round(med[0])), int(round(med[1])), int(round(med[2])))


def warm_mask(img: Image.Image, lo: float = 5.0, hi: float = 11.0) -> Image.Image:
    r, _, b = img.convert("RGB").split()
    return _ramp(ImageChops.subtract(r, b), lo, hi)


def sat_mask(img: Image.Image, lo: float = 4.0, hi: float = 12.0) -> Image.Image:
    r, g, b = img.convert("RGB").split()
    mx = ImageChops.lighter(ImageChops.lighter(r, g), b)
    mn = ImageChops.darker(ImageChops.darker(r, g), b)
    return _ramp(ImageChops.subtract(mx, mn), lo, hi)


def dist_mask(img: Image.Image, lo: float = 10.0, hi: float = 28.0) -> Image.Image:
    bg = np.asarray(_estimate_border_bg(img), dtype=np.float32)
    arr = np.asarray(img.convert("RGB"), dtype=np.float32)
    dist = np.linalg.norm(arr - bg[None, None, :], axis=2)
    norm = np.clip((dist - lo) * (255.0 / max(1.0, hi - lo)), 0, 255).astype(np.uint8)
    return Image.fromarray(norm, mode="L")


def cutout_asset(
    img: Image.Image,
    *,
    mode: str = "auto",
    lo: float = 5.0,
    hi: float = 11.0,
    denoise: bool = False,
) -> tuple[Image.Image, tuple[int, int, int, int], str]:
    """Extract RGBA asset from solid or subtly graded light/neutral backdrop."""
    rgb = img.convert("RGB")
    candidates = {
        "warm": lambda: warm_mask(rgb, lo, hi),
        "sat": lambda: sat_mask(rgb, lo, hi),
        "dist": lambda: dist_mask(rgb, max(8.0, lo * 2.0), max(22.0, hi * 2.4)),
    }
    if mode == "auto":
        best_mode = None
        best_alpha = None
        best_area = None
        w, h = rgb.size
        canvas_area = w * h
        for name, fn in candidates.items():
            alpha = fn()
            bbox = alpha.point(lambda p: 255 if p > 24 else 0).getbbox()
            if not bbox:
                continue
            area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])
            if area >= canvas_area * 0.98 and best_alpha is not None:
                continue
            if best_area is None or area < best_area:
                best_area = area
                best_mode = name
                best_alpha = alpha
        if best_alpha is None:
            best_mode = "dist"
            best_alpha = candidates["dist"]()
        alpha = best_alpha
        chosen = best_mode
    elif mode in candidates:
        chosen = mode
        alpha = candidates[mode]()
    else:
        raise ValueError(f"Unsupported cutout mode {mode!r}; use auto, warm, sat, or dist.")

    if denoise:
        alpha = alpha.filter(ImageFilter.MedianFilter(3)).filter(ImageFilter.GaussianBlur(0.8))

    bbox = alpha.point(lambda p: 255 if p > 12 else 0).getbbox() or (0, 0, rgb.width, rgb.height)
    rgba = rgb.copy()
    rgba.putalpha(alpha)
    return rgba.crop(bbox), bbox, chosen


def _measure_content_height(img: Image.Image, ref_box: tuple[int, int, int, int]) -> int:
    rx0, ry0, rx1, ry1 = validate_box(ref_box, img.size)
    crop = img.convert("RGB").crop((rx0, ry0, rx1, ry1))
    _, bbox, _ = cutout_asset(crop, mode="auto")
    return max(1, bbox[3] - bbox[1])


def replace_region(
    base_img: Image.Image,
    replacement: Image.Image,
    box: tuple[int, int, int, int],
    *,
    fit: str = "contain",
    align_height: int | None = None,
    ref_box: tuple[int, int, int, int] | None = None,
    baseline_margin: int = 8,
    shadow: bool = False,
    feather: int = 7,
    strip: int = 20,
    warm_tol: int | None = None,
) -> tuple[Image.Image, dict]:
    """Replace a single region inside box (X0 Y0 X1 Y1) while preserving all outside pixels."""
    x0, y0, x1, y1 = validate_box(box, base_img.size)
    bw, bh = x1 - x0, y1 - y0
    before = base_img.convert("RGB")
    out = before.copy()

    rows = sample_row_colors(before, (x0, y0, x1, y1), strip=strip, warm_tol=warm_tol)
    patch_region(out, (x0, y0, x1, y1), rows=rows, feather=feather, strip=strip, warm_tol=warm_tol)

    rep_rgba = replacement.convert("RGBA")
    rw, rh = rep_rgba.size
    region_layer = out.crop((x0, y0, x1, y1)).convert("RGBA")

    if fit == "fill":
        resized = rep_rgba.resize((bw, bh), Image.Resampling.LANCZOS)
        paste_pos = (0, 0)
        target_size = (bw, bh)
    else:
        target_h = align_height
        if target_h is None and ref_box is not None:
            target_h = _measure_content_height(before, ref_box)
        if target_h is None:
            target_h = max(1, bh - baseline_margin * 2)
        scale = min(target_h / float(rh), (bw - 4) / float(rw))
        nw, nh = max(1, round(rw * scale)), max(1, round(rh * scale))
        resized = rep_rgba.resize((nw, nh), Image.Resampling.LANCZOS)
        cx = bw / 2.0
        baseline = bh - baseline_margin
        if shadow:
            sh_mask = Image.new("L", (bw, bh), 0)
            sd = ImageDraw.Draw(sh_mask)
            half_w = max(8, int(round(nw * 0.34)))
            half_h = max(3, int(round(nh * 0.045)))
            sd.ellipse([cx - half_w, baseline - half_h, cx + half_w, baseline + half_h], fill=95)
            sh_mask = sh_mask.filter(ImageFilter.GaussianBlur(max(2, half_h)))
            shadow_fill = Image.new("RGBA", (bw, bh), (60, 68, 62, 255))
            region_layer.paste(shadow_fill, (0, 0), sh_mask)
        paste_pos = (round(cx - nw / 2.0), round(baseline - nh))
        target_size = (nw, nh)

    region_layer.alpha_composite(resized, paste_pos)
    out.paste(region_layer.convert("RGB"), (x0, y0))
    invariance = measure_outside_box_delta(before, out, (x0, y0, x1, y1))
    return out, {
        "box": [x0, y0, x1, y1],
        "fit": fit,
        "placed_size": list(target_size),
        "placed_offset_in_box": list(paste_pos),
        "shadow": shadow,
        **invariance,
    }


def retype_box(
    base_img: Image.Image,
    box: tuple[int, int, int, int],
    fields: list[tuple[str, str]],
    *,
    grid: str = "1x1",
    label_size: int = 26,
    value_size: int = 25,
    label_color: str | None = None,
    value_color: str | None = None,
    auto_contrast: bool = True,
    font: str | None = None,
    font_bold: str | None = None,
    feather: int = 5,
    strip: int = 20,
    min_contrast: float = 4.5,
) -> tuple[Image.Image, dict]:
    """Deterministically clear and redraw a text/legend grid inside box with WCAG verification."""
    x0, y0, x1, y1 = validate_box(box, base_img.size)
    bw, bh = x1 - x0, y1 - y0
    before = base_img.convert("RGB")
    out = before.copy()

    rows = sample_row_colors(before, (x0, y0, x1, y1), strip=strip)
    patch_region(out, (x0, y0, x1, y1), rows=rows, feather=feather, strip=strip)

    med_bg_arr = np.median(np.asarray(list(rows.values()), dtype=np.float32), axis=0)
    bg_hex = rgb_to_hex((float(med_bg_arr[0]), float(med_bg_arr[1]), float(med_bg_arr[2])))

    pref_label = normalize_hex(label_color) if label_color else None
    pref_value = normalize_hex(value_color) if value_color else None
    if auto_contrast or pref_label is None:
        lbl_choice = select_accessible_ink(bg_hex, pref_label, min_ratio=min_contrast, kind="ink")
        resolved_label = lbl_choice["hex"]
        label_ratio = lbl_choice["ratio"]
        label_adjusted = lbl_choice["adjusted"]
    else:
        resolved_label = pref_label
        label_ratio = contrast_ratio(resolved_label, bg_hex)
        label_adjusted = False

    if auto_contrast or pref_value is None:
        val_choice = select_accessible_ink(bg_hex, pref_value, min_ratio=min_contrast, kind="muted")
        resolved_value = val_choice["hex"]
        value_ratio = val_choice["ratio"]
        value_adjusted = val_choice["adjusted"]
    else:
        resolved_value = pref_value
        value_ratio = contrast_ratio(resolved_value, bg_hex)
        value_adjusted = False

    cols, nrows = (int(v) for v in grid.lower().split("x"))
    if len(fields) > cols * nrows:
        nrows = math.ceil(len(fields) / max(1, cols))

    f_label = load_font(label_size, "cn-bold", font_bold or font)
    f_value = load_font(value_size, "cn", font)

    region_img = out.crop((x0, y0, x1, y1))
    draw = ImageDraw.Draw(region_img)
    col_w = bw / float(max(1, cols))
    row_h = bh / float(max(1, nrows))
    value_offset = round(label_size * 1.45)
    overflow_warnings = []

    for idx, (lbl, val) in enumerate(fields):
        col = idx % cols
        row = idx // cols
        px = col_w * col + 4
        py = row_h * row + 4
        draw.text((px, py), lbl, font=f_label, fill="#" + resolved_label)
        lbl_w = draw.textlength(lbl, font=f_label)
        if lbl_w > col_w - 8:
            overflow_warnings.append(f"'{lbl}' width {lbl_w:.0f}px exceeds column width {col_w:.0f}px")
        if val:
            draw.text((px, py + value_offset), val, font=f_value, fill="#" + resolved_value)
            val_w = draw.textlength(val, font=f_value)
            if val_w > col_w - 8:
                overflow_warnings.append(f"'{val}' width {val_w:.0f}px exceeds column width {col_w:.0f}px")

    out.paste(region_img, (x0, y0))
    invariance = measure_outside_box_delta(before, out, (x0, y0, x1, y1))
    return out, {
        "box": [x0, y0, x1, y1],
        "grid": f"{cols}x{nrows}",
        "fields_count": len(fields),
        "measured_bg_hex": bg_hex,
        "label_color": resolved_label,
        "label_contrast_ratio": label_ratio,
        "label_adjusted": label_adjusted,
        "value_color": resolved_value,
        "value_contrast_ratio": value_ratio,
        "value_adjusted": value_adjusted,
        "wcag_passed": label_ratio >= min_contrast and value_ratio >= min_contrast,
        "overflow_warnings": overflow_warnings,
        **invariance,
    }


def _parse_fields(raw: str) -> list[tuple[str, str]]:
    fields = []
    for part in raw.split(","):
        text = part.strip()
        if not text:
            continue
        if ":" in text:
            k, v = text.split(":", 1)
            fields.append((k.strip(), v.strip()))
        else:
            fields.append((text, ""))
    return fields


def main() -> None:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_cut = sub.add_parser("cutout", help="Extract RGBA stamp from solid/gradient light background")
    p_cut.add_argument("input", type=Path)
    p_cut.add_argument("output", type=Path)
    p_cut.add_argument("--mode", choices=("auto", "warm", "sat", "dist"), default="auto")
    p_cut.add_argument("--lo", type=float, default=5.0)
    p_cut.add_argument("--hi", type=float, default=11.0)
    p_cut.add_argument("--denoise", action="store_true")

    p_patch = sub.add_parser("patch-region", help="Erase box (X0 Y0 X1 Y1) using feathered adjacent background strips")
    p_patch.add_argument("--base", type=Path, required=True)
    p_patch.add_argument("--out", type=Path, required=True)
    p_patch.add_argument("--box", nargs=4, type=int, required=True, metavar=("X0", "Y0", "X1", "Y1"))
    p_patch.add_argument("--feather", type=int, default=7)
    p_patch.add_argument("--strip", type=int, default=20)
    p_patch.add_argument("--warm-tol", type=int, default=None)

    p_rep = sub.add_parser("replace-region", help="Replace one inset or symbol inside box (X0 Y0 X1 Y1)")
    p_rep.add_argument("--base", type=Path, required=True)
    p_rep.add_argument("--replacement", type=Path, required=True)
    p_rep.add_argument("--out", type=Path, required=True)
    p_rep.add_argument("--box", nargs=4, type=int, required=True, metavar=("X0", "Y0", "X1", "Y1"))
    p_rep.add_argument("--fit", choices=("contain", "fill"), default="contain")
    p_rep.add_argument("--height", type=int, default=None)
    p_rep.add_argument("--ref-box", nargs=4, type=int, default=None, metavar=("X0", "Y0", "X1", "Y1"))
    p_rep.add_argument("--shadow", action="store_true")
    p_rep.add_argument("--feather", type=int, default=7)
    p_rep.add_argument("--strip", type=int, default=20)

    p_txt = sub.add_parser("retype-box", help="Clear and deterministically re-typeset text grid inside box (X0 Y0 X1 Y1)")
    p_txt.add_argument("--base", type=Path, required=True)
    p_txt.add_argument("--out", type=Path, required=True)
    p_txt.add_argument("--box", nargs=4, type=int, required=True, metavar=("X0", "Y0", "X1", "Y1"))
    p_txt.add_argument("--fields", required=True, help="Comma-separated Label:Value pairs")
    p_txt.add_argument("--grid", default="2x2")
    p_txt.add_argument("--label-size", type=int, default=26)
    p_txt.add_argument("--value-size", type=int, default=25)
    p_txt.add_argument("--label-color", default=None)
    p_txt.add_argument("--value-color", default=None)
    p_txt.add_argument("--no-auto-contrast", action="store_true")
    p_txt.add_argument("--font", default=None)
    p_txt.add_argument("--font-bold", default=None)

    args = parser.parse_args()
    if args.command == "cutout":
        with Image.open(args.input) as im:
            rgba, bbox, chosen = cutout_asset(im, mode=args.mode, lo=args.lo, hi=args.hi, denoise=args.denoise)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        rgba.save(args.output)
        print(json.dumps({"output": str(args.output), "mode": chosen, "bbox": list(bbox), "size": list(rgba.size)}, ensure_ascii=False))
    elif args.command == "patch-region":
        with Image.open(args.base) as raw:
            before = raw.convert("RGB")
        after = before.copy()
        patch_region(after, tuple(args.box), feather=args.feather, strip=args.strip, warm_tol=args.warm_tol)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        after.save(args.out)
        report = {"output": str(args.out), "box": list(args.box), **measure_outside_box_delta(before, after, tuple(args.box))}
        print(json.dumps(report, ensure_ascii=False))
    elif args.command == "replace-region":
        with Image.open(args.base) as base_im, Image.open(args.replacement) as rep_im:
            out, report = replace_region(
                base_im,
                rep_im,
                tuple(args.box),
                fit=args.fit,
                align_height=args.height,
                ref_box=tuple(args.ref_box) if args.ref_box else None,
                shadow=args.shadow,
                feather=args.feather,
                strip=args.strip,
            )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        out.save(args.out)
        print(json.dumps({"output": str(args.out), **report}, ensure_ascii=False))
    elif args.command == "retype-box":
        with Image.open(args.base) as base_im:
            out, report = retype_box(
                base_im,
                tuple(args.box),
                _parse_fields(args.fields),
                grid=args.grid,
                label_size=args.label_size,
                value_size=args.value_size,
                label_color=args.label_color,
                value_color=args.value_color,
                auto_contrast=not args.no_auto_contrast,
                font=args.font,
                font_bold=args.font_bold,
            )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        out.save(args.out)
        print(json.dumps({"output": str(args.out), **report}, ensure_ascii=False))


if __name__ == "__main__":
    main()

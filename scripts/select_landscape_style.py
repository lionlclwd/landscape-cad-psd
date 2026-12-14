"""Suggest landscape plan styles, diagnose reference images, and emit a Photoshop replication recipe."""
import argparse
import json
import re
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
from north_arrow import preset_info
from surface_profiles import finish_info
from PIL import Image, ImageFilter, ImageOps

from _io_utils import configure_utf8_stdio
from board_style import DEFAULT_LINEWORK
from aesthetic_system import (
    PALETTE_ROLE_TO_RECIPE_KEY,
    build_aesthetic_plan,
    matches_forbidden,
    parse_brand_colors,
    parse_forbidden_colors,
    parse_ref_image_args,
    resolve_reference_roles,
    shift_away_from_forbidden,
)

CLAUSE_SPLIT_RE = re.compile(r"[，。；！？、,.;!?\r\n]+")
NEGATION_CORE = (
    r"(?:(?:不需要|不想要|不希望|不想|不要|避免|弱化|降低|排除|拒绝|去掉)(?:\s*(?:使用|采用|用|做|选))?"
    r"|别用|别做|别太|不用|不采用|不选|非"
    r"|\bno\b|\bnot\b|\bavoid\b|\bwithout\b|\bexclude\b)"
)
NEGATION_CUE_RE = re.compile(NEGATION_CORE, re.I)
POLARITY_BOUNDARY_RE = re.compile(
    rf"(?P<neg>(?:(?:但是|但|不过|而且|且|并|也|同时|\bbut\b|\band\b)\s*)?{NEGATION_CORE})"
    rf"|(?P<pos>(?:(?:但是|但|不过|\bbut\b)\s*)?"
    rf"(?:而是|改用|改为|换成|保留|只要|仅要|优先用|希望用|偏向|\binstead(?:\s+of)?\b|\bprefer\b"
    rf"|(?<![不别非没])(?:使用|采用|用|要(?!求)))"
    rf"|(?:但是|但|不过|\bbut\b)(?!\s*{NEGATION_CORE}))",
    re.I,
)
MIX_CUE_RE = re.compile(
    r"融合|结合|混合|混搭|兼具|兼有|组合|同时|\bmix(?:ed)?\b|\bblend\b|\band\b|\+",
    re.I,
)
CJK_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])")


def load_profiles(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("profiles")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Style profile file must contain a non-empty profiles array.")
    identifiers = set()
    for row in rows:
        if not row.get("id") or row["id"] in identifiers:
            raise ValueError("Every style profile must have a unique id.")
        identifiers.add(row["id"])
        if not row.get("match_phrases") or not row.get("prompt") or not row.get("material_roles"):
            raise ValueError(f"Incomplete style profile {row['id']}.")
    return data


def normalize_text(value):
    return re.sub(r"[\s\W_]+", "", value.casefold())


def normalize_clause(value):
    text = re.sub(r"[^\w\u4e00-\u9fff\s]+", " ", value.casefold())
    text = re.sub(r"\s+", " ", text).strip()
    return CJK_SPACE_RE.sub("", text)


def _split_space_after_negation(piece):
    """Split '不要浓绿 水彩淡彩' into ['不要浓绿', '水彩淡彩'] when whitespace separates negated term from new positive style phrase."""
    if NEGATION_CUE_RE.search(piece) is None:
        return [piece]
    tokens = piece.split()
    if len(tokens) < 2:
        return [piece]
    # Keep negation cue + its immediate target token together; split subsequent CJK/style tokens lacking negation cues.
    out = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if NEGATION_CUE_RE.search(tok):
            # If the negation cue alone is the whole token (e.g. '不要 浓绿'), attach the immediately following target token.
            m = NEGATION_CUE_RE.search(tok)
            if m and not tok[m.end():].strip() and i + 1 < len(tokens) and not NEGATION_CUE_RE.search(tokens[i + 1]):
                out.append(f"{tok} {tokens[i + 1]}")
                i += 2
            else:
                out.append(tok)
                i += 1
        else:
            if out and not NEGATION_CUE_RE.search(out[-1]):
                out[-1] = f"{out[-1]} {tok}"
            else:
                out.append(tok)
            i += 1
    return out


def split_clauses(user_text):
    clauses = []
    for segment in CLAUSE_SPLIT_RE.split(user_text or ""):
        segment = segment.strip()
        if not segment:
            continue
        cuts = [0]
        polarity = "positive"
        last_neg_end = -1
        for match in POLARITY_BOUNDARY_RE.finditer(segment):
            kind = match.lastgroup
            start = match.start()
            if kind == "neg":
                if start > cuts[-1] and segment[cuts[-1]:start].strip():
                    cuts.append(start)
                polarity = "negative"
                last_neg_end = match.end()
            else:
                if polarity == "negative":
                    # Do not split a verb attached directly to the negation trigger (e.g. "避免采用").
                    if not segment[max(cuts[-1], last_neg_end):start].strip():
                        continue
                    if start > cuts[-1] and segment[cuts[-1]:start].strip():
                        cuts.append(start)
                    polarity = "positive"
        cuts.append(len(segment))
        for a, b in zip(cuts, cuts[1:]):
            piece = segment[a:b].strip()
            if piece:
                clauses.extend(_split_space_after_negation(piece))
    return clauses


def term_matches_in_clause(clause_text, term):
    term_norm = normalize_clause(term)
    if not term_norm:
        return []
    if term_norm.isascii():
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(term_norm)}(?![a-z0-9])", re.I)
        return [match.start() for match in pattern.finditer(clause_text)]
    compact_clause = normalize_text(clause_text)
    compact_term = normalize_text(term)
    positions = []
    start = 0
    while compact_term:
        idx = compact_clause.find(compact_term, start)
        if idx < 0:
            break
        positions.append(idx)
        start = idx + len(compact_term)
    return positions


def clause_negation_span(clause_text):
    match = NEGATION_CUE_RE.search(clause_text)
    return match.start() if match else None


def is_negated(text, term):
    """Backward-compatible helper returning whether the latest occurrence of term is negated."""
    last_polarity = None
    for clause in split_clauses(text):
        norm_clause = normalize_clause(clause)
        if not term_matches_in_clause(norm_clause, term):
            continue
        neg_pos = clause_negation_span(norm_clause)
        if neg_pos is not None:
            last_polarity = "negative"
        else:
            last_polarity = "positive"
    return last_polarity == "negative"


def has_explicit_mix(user_text):
    if not user_text:
        return False
    for clause in split_clauses(user_text):
        norm_clause = normalize_clause(clause)
        if clause_negation_span(norm_clause) is not None:
            continue
        if MIX_CUE_RE.search(clause):
            return True
    return False


def _rgb_to_hex(rgb):
    return "".join(f"{int(np.clip(round(float(c)), 0, 255)):02X}" for c in rgb)


def _bucket_median_hex(rgb_flat, mask_flat, min_count):
    count = int(np.count_nonzero(mask_flat))
    if count < min_count:
        return None
    med = np.median(rgb_flat[mask_flat], axis=0)
    return {
        "hex": _rgb_to_hex(med),
        "ratio": round(count / max(1, len(rgb_flat)), 4),
    }


def _color_grid(image):
    return image.convert("RGB").resize((8, 8), Image.Resampling.BOX).tobytes()


@lru_cache(maxsize=32)
def _gallery_grid(profile_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", profile_id):
        return None
    sample = Path(__file__).resolve().parents[1] / "assets" / "style-previews" / f"{profile_id}.png"
    if sample.is_file():
        with Image.open(sample) as image:
            return np.frombuffer(_color_grid(image), dtype=np.uint8)
    return None


def image_features(image_path):
    with Image.open(image_path) as source:
        image = ImageOps.exif_transpose(source)
        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            background = Image.new("RGBA", rgba.size, "white")
            image = Image.alpha_composite(background, rgba).convert("RGB")
        else:
            image = image.convert("RGB")
        original_width, original_height = image.size
        color_grid = _color_grid(image).hex()
        image.thumbnail((200, 200), Image.Resampling.LANCZOS)
        rgb = np.asarray(image, dtype=np.uint8)
        hsv = np.asarray(image.convert("HSV"), dtype=np.uint8)
        gray_img = image.convert("L")
        gray = np.asarray(gray_img, dtype=np.uint8)
        edges = np.asarray(gray_img.filter(ImageFilter.FIND_EDGES), dtype=np.uint8)

    h_full = hsv[:, :, 0]
    s_full = hsv[:, :, 1]
    v_full = hsv[:, :, 2]
    full_count = int(h_full.size)

    # Trim uniform white/black margins (>= 85% uniform border) for active-canvas color statistics
    nw_full = (v_full >= 242) & (s_full <= 18)
    dk_full = v_full <= 24
    bh_m = max(1, rgb.shape[0] // 20)
    bw_m = max(1, rgb.shape[1] // 20)
    bmask = np.zeros_like(nw_full, dtype=bool)
    bmask[:bh_m, :] = True
    bmask[-bh_m:, :] = True
    bmask[:, :bw_m] = True
    bmask[:, -bw_m:] = True
    ac0, ar0, ac1, ar1 = 0, 0, rgb.shape[1], rgb.shape[0]
    if float(nw_full[bmask].mean()) >= 0.85 and np.any(~nw_full):
        rr = np.any(~nw_full, axis=1)
        cc = np.any(~nw_full, axis=0)
        r0, r1 = int(np.argmax(rr)), int(len(rr) - np.argmax(rr[::-1]))
        c0, c1 = int(np.argmax(cc)), int(len(cc) - np.argmax(cc[::-1]))
        if (r1 - r0) >= max(24, rgb.shape[0] // 4) and (c1 - c0) >= max(24, rgb.shape[1] // 4):
            ac0, ar0, ac1, ar1 = c0, r0, c1, r1
    elif float(dk_full[bmask].mean()) >= 0.85 and np.any(~dk_full):
        rr = np.any(~dk_full, axis=1)
        cc = np.any(~dk_full, axis=0)
        r0, r1 = int(np.argmax(rr)), int(len(rr) - np.argmax(rr[::-1]))
        c0, c1 = int(np.argmax(cc)), int(len(cc) - np.argmax(cc[::-1]))
        if (r1 - r0) >= max(24, rgb.shape[0] // 4) and (c1 - c0) >= max(24, rgb.shape[1] // 4):
            ac0, ar0, ac1, ar1 = c0, r0, c1, r1

    active_area_ratio = float((ac1 - ac0) * (ar1 - ar0)) / max(1, full_count)
    rgb_ac = rgb[ar0:ar1, ac0:ac1]
    h = h_full[ar0:ar1, ac0:ac1]
    s = s_full[ar0:ar1, ac0:ac1]
    v = v_full[ar0:ar1, ac0:ac1]
    gray_ac = gray[ar0:ar1, ac0:ac1]
    edges_ac = edges[ar0:ar1, ac0:ac1]
    pixel_count = int(h.size)

    green_mask = (h >= 34) & (h <= 118) & (s >= 42) & (v >= 42)
    pastel_green_mask = (h >= 34) & (h <= 122) & (s >= 16) & (s < 42) & (v >= 50)
    blue_mask = (h >= 123) & (h <= 198) & (s >= 42) & (v >= 42)
    pastel_blue_mask = (h >= 118) & (h <= 204) & (s >= 14) & (s < 42) & (v >= 65)
    warm_earth_mask = (h >= 6) & (h <= 33) & (s >= 26) & (v >= 50)
    neutral_mask = s <= 42
    chromatic_mask = (s >= 31) & (v >= 20) & (v <= 245)
    high_sat_mask = (s >= 165) & (v >= 60)
    dark_mask = v <= 56
    charcoal_mask = (v >= 40) & (v <= 120) & (s <= 40)
    white_mask = v >= 251
    bright_mask = v >= 215
    non_landscape_hue = ((h >= 195) & (h <= 248)) | (h <= 14) | (h >= 249)
    vivid_non_landscape_mask = non_landscape_hue & (s >= 145) & (v >= 70)

    # Additional render-medium cues (nightscape glow, flat vector fill, coral accent, warm paper, ultra-pale pastel collage)
    glow_mask = (v >= 210) & ((s <= 135) | (h <= 42) | ((h >= 115) & (h <= 178)))
    nightscape_glow_ratio = float(np.count_nonzero(glow_mask)) / pixel_count
    coral_accent_ratio = float(np.count_nonzero(((h <= 14) | (h >= 242)) & (s >= 120) & (v >= 120))) / pixel_count
    warm_paper_ratio = float(np.count_nonzero((h >= 10) & (h <= 38) & (s >= 10) & (s <= 50) & (v >= 195))) / pixel_count
    gx = np.abs(np.diff(gray_ac.astype(np.int16), axis=1))
    gy = np.abs(np.diff(gray_ac.astype(np.int16), axis=0))
    flat_fill_ratio = float(np.mean((gx[:-1, :] <= 3) & (gy[:, :-1] <= 3))) if gray_ac.shape[0] > 2 and gray_ac.shape[1] > 2 else 0.0
    soft_pastel_green = float(np.count_nonzero((h >= 34) & (h <= 118) & (s >= 10) & (v >= 50) & (v <= 245))) / pixel_count
    soft_pastel_blue = float(np.count_nonzero((h >= 118) & (h <= 200) & (s >= 10) & (v >= 50) & (v <= 245))) / pixel_count
    soft_pastel_warm = float(np.count_nonzero((h >= 6) & (h <= 33) & (s >= 10) & (v >= 50) & (v <= 245))) / pixel_count
    soft_pastel_chromatic = float(np.count_nonzero((s >= 10) & (v >= 45) & (v <= 245))) / pixel_count
    pastel_hue_family_count = int(soft_pastel_green >= 0.02) + int(soft_pastel_blue >= 0.02) + int(soft_pastel_warm >= 0.02)

    val_norm = v.astype(np.float64) / 255.0
    gray_norm = gray_ac.astype(np.float64) / 255.0
    brightness_p10, brightness_p90 = [float(x) for x in np.percentile(val_norm, [10, 90])]
    luma_p10, luma_p90 = [float(x) for x in np.percentile(gray_norm, [10, 90])]
    edge_density = float(np.count_nonzero(edges_ac >= 30)) / pixel_count
    texture_energy = float(edges_ac.mean()) / 255.0

    bh = max(1, rgb.shape[0] // 15)
    bw = max(1, rgb.shape[1] // 15)
    border_rgb = np.concatenate([
        rgb[:bh].reshape(-1, 3),
        rgb[-bh:].reshape(-1, 3),
        rgb[:, :bw].reshape(-1, 3),
        rgb[:, -bw:].reshape(-1, 3),
    ], axis=0)
    bg_med = np.median(border_rgb, axis=0)
    bg_hex = _rgb_to_hex(bg_med)
    bg_luma = float((0.299 * bg_med[0] + 0.587 * bg_med[1] + 0.114 * bg_med[2]) / 255.0)

    rgb_flat = rgb_ac.reshape(-1, 3)
    h_flat = h.ravel()
    s_flat = s.ravel()
    v_flat = v.ravel()
    min_bucket = max(25, int(pixel_count * 0.008))

    all_green = (green_mask | pastel_green_mask).ravel()
    dark_green = all_green & (v_flat < 155)
    light_green = all_green & (v_flat >= 155)
    all_blue = (blue_mask | pastel_blue_mask).ravel()
    paving_neutral = (s_flat <= 36) & (v_flat >= 130) & (v_flat <= 238)
    warm_sand = (h_flat >= 12) & (h_flat <= 34) & (s_flat >= 18) & (v_flat >= 145)
    accent_warm = ((h_flat <= 14) | (h_flat >= 235)) & (s_flat >= 65) & (v_flat >= 75)

    semantic_palette = {"background": {"hex": bg_hex, "luminance": round(bg_luma, 4)}}
    for bucket_name, mask_flat in [
        ("canopy_dark_green", dark_green),
        ("lawn_light_green", light_green),
        ("water_blue", all_blue),
        ("paving_neutral", paving_neutral),
        ("warm_earth_sand", warm_sand),
        ("accent_warm", accent_warm),
    ]:
        entry = _bucket_median_hex(rgb_flat, mask_flat, min_bucket)
        if entry is not None:
            semantic_palette[bucket_name] = entry

    green_ratio = float(np.count_nonzero(green_mask)) / pixel_count
    pastel_green_ratio = float(np.count_nonzero(pastel_green_mask)) / pixel_count
    blue_ratio = float(np.count_nonzero(blue_mask)) / pixel_count
    pastel_blue_ratio = float(np.count_nonzero(pastel_blue_mask)) / pixel_count

    return {
        "width": image.width,
        "height": image.height,
        "original_width": original_width,
        "original_height": original_height,
        "color_grid_rgb": color_grid,
        "mean_saturation": round(float(s.mean()) / 255.0, 4),
        "mean_brightness": round(float(val_norm.mean()), 4),
        "brightness_p10": round(brightness_p10, 4),
        "brightness_p90": round(brightness_p90, 4),
        "luminance_spread_p10_p90": round(luma_p90 - luma_p10, 4),
        "chromatic_coverage": round(float(np.count_nonzero(chromatic_mask)) / pixel_count, 4),
        "edge_density": round(edge_density, 4),
        "texture_energy": round(texture_energy, 4),
        "high_saturation_ratio": round(float(np.count_nonzero(high_sat_mask)) / pixel_count, 4),
        "vivid_non_landscape_ratio": round(float(np.count_nonzero(vivid_non_landscape_mask)) / pixel_count, 4),
        "dark_pixel_ratio": round(float(np.count_nonzero(dark_mask)) / pixel_count, 4),
        "charcoal_mass_ratio": round(float(np.count_nonzero(charcoal_mask)) / pixel_count, 4),
        "white_pixel_ratio": round(float(np.count_nonzero(white_mask)) / pixel_count, 4),
        "green_pixel_ratio": round(green_ratio, 4),
        "pastel_green_ratio": round(pastel_green_ratio, 4),
        "total_green_ratio": round(green_ratio + pastel_green_ratio, 4),
        "blue_pixel_ratio": round(blue_ratio, 4),
        "pastel_blue_ratio": round(pastel_blue_ratio, 4),
        "total_blue_ratio": round(blue_ratio + pastel_blue_ratio, 4),
        "warm_earth_ratio": round(float(np.count_nonzero(warm_earth_mask)) / pixel_count, 4),
        "neutral_pixel_ratio": round(float(np.count_nonzero(neutral_mask)) / pixel_count, 4),
        "bright_pixel_ratio": round(float(np.count_nonzero(bright_mask)) / pixel_count, 4),
        "active_canvas_area_ratio": round(active_area_ratio, 4),
        "nightscape_glow_ratio": round(nightscape_glow_ratio, 4),
        "coral_accent_ratio": round(coral_accent_ratio, 4),
        "warm_paper_ratio": round(warm_paper_ratio, 4),
        "flat_fill_ratio": round(flat_fill_ratio, 4),
        "soft_pastel_green_ratio": round(soft_pastel_green, 4),
        "soft_pastel_blue_ratio": round(soft_pastel_blue, 4),
        "soft_pastel_warm_ratio": round(soft_pastel_warm, 4),
        "soft_pastel_chromatic_ratio": round(soft_pastel_chromatic, 4),
        "pastel_hue_family_count": pastel_hue_family_count,
        "background_hex": bg_hex,
        "background_luminance": round(bg_luma, 4),
        "semantic_palette": semantic_palette,
    }


def screen_reference_image(features):
    saturation = features["mean_saturation"]
    chromatic = features.get("chromatic_coverage")
    if chromatic is None:
        chromatic = max(0.0, 1.0 - features["neutral_pixel_ratio"])
    spread = features.get("luminance_spread_p10_p90", features["brightness_p90"] - features["brightness_p10"])
    edge_density = features.get("edge_density", 0.15)
    high_sat = features.get("high_saturation_ratio", 0.0)
    dark_ratio = features.get("dark_pixel_ratio", 0.0)
    total_green = features.get("total_green_ratio", features["green_pixel_ratio"])
    total_blue = features.get("total_blue_ratio", features["blue_pixel_ratio"])
    vivid_non_landscape = features.get("vivid_non_landscape_ratio", 0.0)
    is_pale_pastel_collage = (
        features.get("pastel_hue_family_count", 0) >= 3
        and features.get("soft_pastel_chromatic_ratio", 0.0) >= 0.08
    )
    is_dark_nightscape = (
        dark_ratio >= 0.28
        and 0.01 <= features.get("nightscape_glow_ratio", 0.0) <= 0.25
        and edge_density >= 0.14
        and spread >= 0.30
        and total_green < 0.08
    )

    warnings = []
    if spread < 0.08 and edge_density < 0.04:
        return {"status": "abstained_low_legibility", "abstain": True, "warnings": ["blank_or_uniform_image"]}
    if (
        not is_pale_pastel_collage
        and saturation < 0.03
        and chromatic < 0.05
        and (total_green + total_blue) < 0.04
        and spread < 0.12
        and edge_density < 0.08
    ):
        return {"status": "abstained_low_legibility", "abstain": True, "warnings": ["very_low_render_legibility"]}
    if (
        not is_pale_pastel_collage
        and saturation < 0.025
        and chromatic < 0.035
        and (total_green + total_blue) < 0.04
    ):
        return {"status": "abstained_monochrome_or_linework", "abstain": True, "warnings": ["near_monochrome"]}
    if high_sat >= 0.08 or (saturation >= 0.30 and high_sat >= 0.05) or vivid_non_landscape >= 0.08:
        warnings.append("oversaturated_or_garish_color_risk")
    if dark_ratio >= 0.35 and chromatic < 0.12 and not is_dark_nightscape:
        warnings.append("dark_context_may_reduce_plan_legibility")
    if chromatic < 0.08 and (total_green + total_blue) < 0.03 and spread >= 0.50 and not is_dark_nightscape and not is_pale_pastel_collage:
        warnings.append("low_landscape_color_dominance")
    return {"status": "screened_palette_ok", "abstain": False, "warnings": warnings}


def match_image_styles(features, data):
    screening = screen_reference_image(features)
    if screening["abstain"]:
        return []
    green = features["green_pixel_ratio"]
    pastel_green = features.get("pastel_green_ratio", 0.0)
    total_green = features.get("total_green_ratio", green + pastel_green)
    blue = features["blue_pixel_ratio"]
    pastel_blue = features.get("pastel_blue_ratio", 0.0)
    total_blue = features.get("total_blue_ratio", blue + pastel_blue)
    warm = features.get("warm_earth_ratio", 0.0)
    neutral = features["neutral_pixel_ratio"]
    saturation = features["mean_saturation"]
    brightness = features["mean_brightness"]
    bright = features["bright_pixel_ratio"]
    contrast = features["brightness_p90"] - features["brightness_p10"]
    chromatic = features.get("chromatic_coverage", max(0.0, 1.0 - neutral))
    edge_density = features.get("edge_density", 0.15)
    charcoal = features.get("charcoal_mass_ratio", 0.0)
    bg_luma = features.get("background_luminance", brightness)
    dark_ratio = features.get("dark_pixel_ratio", 0.0)
    glow_ratio = features.get("nightscape_glow_ratio", 0.0)
    coral_accent = features.get("coral_accent_ratio", 0.0)
    warm_paper = features.get("warm_paper_ratio", 0.0)
    flat_fill = features.get("flat_fill_ratio", 0.0)
    texture_energy = features.get("texture_energy", 0.12)
    soft_pastel_warm = features.get("soft_pastel_warm_ratio", 0.0)
    pastel_families = features.get("pastel_hue_family_count", 0)

    evaluations = {}

    if total_blue >= 0.04 and (total_green >= 0.04 or total_blue >= 0.16):
        score = 0.0
        cues = []
        if total_blue >= 0.05:
            score += 1.2
            cues.append("water_area_present")
        if total_blue >= 0.15:
            score += 1.5
            cues.append("prominent_water_body")
        if total_green >= 0.08:
            score += 1.0
            cues.append("shoreline_green_present")
        if total_green >= 0.18 and total_blue >= 0.12:
            score += 1.3
            cues.append("continuous_water_green_corridor")
        elif blue >= 0.05 and bright >= 0.65:
            score += 0.9
            cues.append("waterfront_plaza_water_edge")
        evaluations["waterfront_ecological"] = (score, cues)

    if pastel_green >= 0.075 and saturation <= 0.095 and neutral >= 0.78:
        score = 0.0
        cues = []
        if pastel_green >= 0.085 and pastel_green >= green * 0.85:
            score += 1.6
            cues.append("celadon_sage_canopy_palette")
        if saturation <= 0.065:
            score += 1.2
            cues.append("quiet_low_saturation_ink_wash_tone")
        if 0.012 <= total_blue <= 0.14:
            score += 1.1
            cues.append("courtyard_mist_water_feature")
        if charcoal >= 0.06 and contrast >= 0.35:
            score += 1.0
            cues.append("charcoal_courtyard_architecture_contrast")
        elif neutral >= 0.92 and bg_luma >= 0.78:
            score += 0.9
            cues.append("muted_paper_garden_backdrop")
        if edge_density >= 0.17:
            score += 0.6
            cues.append("detailed_garden_pavilion_linework")
        evaluations["traditional_garden"] = (score, cues)

    if edge_density >= 0.22 and (brightness <= 0.58 or warm >= 0.015 or (total_green >= 0.10 and bg_luma <= 0.55)):
        score = 0.0
        cues = []
        if edge_density >= 0.24:
            score += 1.2
            cues.append("dense_contour_or_site_linework")
        if brightness <= 0.55 or bg_luma <= 0.52:
            score += 1.6
            cues.append("dark_or_charcoal_context_backdrop")
        if warm >= 0.016:
            score += 1.3
            cues.append("warm_rust_or_earth_narrative_accent")
        if total_green >= 0.09 and saturation <= 0.16:
            score += 0.9
            cues.append("terraced_site_vegetation")
        evaluations["terrain_narrative"] = (score, cues)

    if bright >= 0.42 and brightness >= 0.75 and saturation <= 0.14:
        score = 0.0
        cues = []
        if bright >= 0.55 and bg_luma >= 0.82:
            score += 1.4
            cues.append("bright_pale_canvas")
        if neutral >= 0.72:
            score += 1.0
            cues.append("high_neutral_context")
        if saturation <= 0.11:
            score += 1.0
            cues.append("low_mean_saturation")
        if contrast <= 0.44:
            score += 1.0
            cues.append("restrained_tonal_contrast")
        evaluations["pale_editorial"] = (score, cues)

    if total_green >= 0.095 and total_blue < 0.085 and saturation <= 0.18 and 0.45 <= brightness <= 0.91:
        score = 0.0
        cues = []
        if total_green >= 0.11:
            score += 1.2
            cues.append("balanced_gray_green_vegetation")
        if neutral >= 0.72:
            score += 1.1
            cues.append("muted_neutral_architectural_frame")
        if 0.03 <= saturation <= 0.14:
            score += 1.0
            cues.append("restrained_residential_saturation")
        if total_blue < 0.025:
            score += 0.9
            cues.append("inland_residential_palette")
        if edge_density >= 0.20:
            score += 0.6
            cues.append("building_and_road_hierarchy")
        evaluations["residential_gray_green"] = (score, cues)

    if green >= 0.14 and saturation >= 0.095 and bright < 0.74:
        score = 0.0
        cues = []
        if green >= 0.16:
            score += 1.5
            cues.append("rich_green_canopy_ratio")
        if saturation >= 0.11:
            score += 1.1
            cues.append("elevated_color_saturation")
        if chromatic >= 0.22:
            score += 1.0
            cues.append("broad_chromatic_coverage")
        if contrast >= 0.35:
            score += 1.1
            cues.append("layered_tonal_contrast")
        evaluations["lush_realistic_park"] = (score, cues)

    if neutral >= 0.75 and green < 0.08 and total_blue < 0.07 and chromatic >= 0.035:
        score = 0.0
        cues = []
        if neutral >= 0.82:
            score += 1.4
            cues.append("hardscape_neutral_dominance")
        if green < 0.055:
            score += 1.0
            cues.append("limited_vivid_planting")
        if total_blue < 0.035:
            score += 0.8
            cues.append("minimal_water_ratio")
        if contrast >= 0.25:
            score += 0.8
            cues.append("readable_figure_ground")
        if edge_density >= 0.22:
            score += 0.8
            cues.append("architectural_paving_linework")
        evaluations["urban_hardscape"] = (score, cues)

    # New v4 render_medium styles: luminous-nightscape, editorial_collage, flat_fresh_vector, watercolor_handdrawn
    if dark_ratio >= 0.26 and brightness <= 0.46 and total_green < 0.08 and 0.01 <= glow_ratio <= 0.26:
        score = 0.0
        cues = []
        if dark_ratio >= 0.30:
            score += 1.6
            cues.append("dark_nightscape_base")
        if 0.015 <= glow_ratio <= 0.22:
            score += 1.4
            cues.append("luminous_lighting_nodes_and_paths")
        if soft_pastel_warm >= 0.10 or warm >= 0.03:
            score += 1.0
            cues.append("warm_golden_illumination_wash")
        if edge_density >= 0.14:
            score += 0.8
            cues.append("crisp_white_night_plan_linework")
        evaluations["luminous-nightscape"] = (score, cues)

    if brightness >= 0.80 and saturation <= 0.07 and neutral >= 0.84 and (pastel_families >= 3 or (flat_fill >= 0.42 and soft_pastel_warm >= 0.03)):
        score = 0.0
        cues = []
        if pastel_families >= 3:
            score += 1.8
            cues.append("three_hue_morandi_pastel_collage")
        if bg_luma >= 0.80 and neutral >= 0.86:
            score += 1.2
            cues.append("pale_gray_white_collage_ground")
        if flat_fill >= 0.42:
            score += 0.9
            cues.append("flat_matte_paper_material_blocks")
        if edge_density >= 0.16:
            score += 0.8
            cues.append("crisp_architectural_collage_linework")
        evaluations["editorial_collage"] = (score, cues)

    if brightness >= 0.75 and flat_fill >= 0.42 and total_green >= 0.16 and 0.075 <= saturation <= 0.20 and dark_ratio <= 0.03:
        score = 0.0
        cues = []
        if flat_fill >= 0.46:
            score += 1.4
            cues.append("clean_flat_vector_fill_surfaces")
        if total_green >= 0.22 and brightness >= 0.78:
            score += 1.1
            cues.append("fresh_bright_greenery")
        if coral_accent >= 0.005:
            score += 1.3
            cues.append("vivid_coral_or_track_accent_pop")
        if neutral >= 0.48 and bg_luma >= 0.72:
            score += 0.8
            cues.append("clean_light_street_and_paper_frame")
        evaluations["flat_fresh_vector"] = (score, cues)

    if brightness >= 0.72 and 0.045 <= saturation <= 0.165 and dark_ratio <= 0.03 and (warm_paper >= 0.05 or (texture_energy <= 0.11 and total_green >= 0.18)):
        score = 0.0
        cues = []
        if warm_paper >= 0.08:
            score += 1.7
            cues.append("warm_watercolor_paper_backdrop")
        elif warm_paper >= 0.04:
            score += 1.0
            cues.append("subtle_warm_paper_tint")
        if texture_energy <= 0.12 and edge_density <= 0.26:
            score += 1.0
            cues.append("soft_handdrawn_wash_edges")
        if total_green >= 0.20 and saturation <= 0.14:
            score += 1.1
            cues.append("gentle_watercolor_canopy_wash")
        if flat_fill <= 0.58:
            score += 0.6
            cues.append("organic_paper_grain_variation")
        evaluations["watercolor_handdrawn"] = (score, cues)

    profile_by_id = {profile["id"]: profile for profile in data["profiles"]}
    if data.get('version')==5:
        from style_asset_cases import SITE_DEFAULTS
        evaluations={key:evaluations[site] for key,site in SITE_DEFAULTS.items() if site in evaluations}
        for profile_id,profile in profile_by_id.items():
            reference=profile.get('image_signature')
            if not reference:
                continue
            distance=float(np.mean([abs(features.get(key,0)-value) for key,value in reference.items()]))
            score,cues=evaluations.get(profile_id,(0,[]))
            evaluations[profile_id]=(score*.35+5.5*np.exp(-distance*14), [*cues,'source_plan_similarity'])
    # The published crop and its full source board have very different coverage.
    # Use the spatial signature only for close reproductions of a gallery crop.
    if features.get("color_grid_rgb"):
        grid = np.frombuffer(bytes.fromhex(features["color_grid_rgb"]), dtype=np.uint8).astype(np.int16)
        for profile_id in profile_by_id:
            reference = _gallery_grid(profile_id)
            if reference is not None:
                error = float(np.mean(np.abs(grid - reference)))
                if error <= 4:
                    evaluations[profile_id] = (10 - error / 2, ["gallery_sample_layout"])
    matches = []
    for profile_id, (score, cues) in evaluations.items():
        if score < 2.6 or profile_id not in profile_by_id:
            continue
        profile = profile_by_id[profile_id]
        matches.append({
            "id": profile_id,
            "name": profile["name"],
            "axis": profile.get("axis", "site_domain"),
            "visual_direction": profile["visual_direction"],
            "material_roles": profile["material_roles"],
            "plant_roles": profile.get("plant_roles", {}),
            "material_visual_notes": profile.get("material_visual_notes", {}),
            "score": round(score, 2),
            "confidence_score": round(min(1.0, score / 4.8), 2),
            "matched_cues": cues,
        })
    matches.sort(key=lambda row: (-row["score"], row["id"]))
    return matches[:4]


def match_to_profiles(profile_ids, data):
    by_id = {profile["id"]: profile for profile in data["profiles"]}
    return [by_id[profile_id] for profile_id in profile_ids if profile_id in by_id]


def analyze_text_preferences(user_text, data):
    clauses = [normalize_clause(clause) for clause in split_clauses(user_text)]
    clause_polarity = [
        "negative" if clause_negation_span(clause) is not None else "positive"
        for clause in clauses
    ]

    profile_hits = {}
    positive_aliases_by_profile = {}
    excluded_profiles = []

    for profile in data["profiles"]:
        pid = profile["id"]
        phrase_terms = list(dict.fromkeys(profile["match_phrases"]))
        alias_terms = list(dict.fromkeys(profile["aliases"]))
        pos_phrases = []
        pos_aliases = []
        neg_aliases = []
        last_pos_idx = -1
        last_neg_alias_idx = -1
        last_neg_any_idx = -1

        def scan_term(term):
            pos_i = -1
            neg_i = -1
            for idx, clause in enumerate(clauses):
                if term_matches_in_clause(clause, term):
                    if clause_polarity[idx] == "negative":
                        neg_i = idx
                    else:
                        pos_i = idx
            return pos_i, neg_i

        for term in alias_terms:
            pos_i, neg_i = scan_term(term)
            if pos_i > neg_i and pos_i >= 0:
                pos_aliases.append(term)
                last_pos_idx = max(last_pos_idx, pos_i)
            elif neg_i >= 0:
                neg_aliases.append(term)
                last_neg_alias_idx = max(last_neg_alias_idx, neg_i)
                last_neg_any_idx = max(last_neg_any_idx, neg_i)

        for term in phrase_terms:
            pos_i, neg_i = scan_term(term)
            if pos_i > neg_i and pos_i >= 0:
                pos_phrases.append(term)
                last_pos_idx = max(last_pos_idx, pos_i)
            elif neg_i >= 0:
                last_neg_any_idx = max(last_neg_any_idx, neg_i)

        if (last_neg_alias_idx >= 0 and last_pos_idx <= last_neg_alias_idx) or (
            last_neg_any_idx >= 0 and not pos_aliases and not pos_phrases
        ):
            excluded_profiles.append(pid)
            continue

        profile_hits[pid] = {
            "profile": profile,
            "phrases": pos_phrases,
            "aliases": pos_aliases,
        }
        positive_aliases_by_profile[pid] = [
            normalize_text(alias) for alias in pos_aliases if len(normalize_text(alias)) >= 3
        ]

    results = []
    for pid, hit in profile_hits.items():
        profile = hit["profile"]
        other_specific_aliases = [
            alias
            for other_pid, aliases in positive_aliases_by_profile.items()
            if other_pid != pid
            for alias in aliases
        ]
        matched_aliases = [
            term for term in hit["aliases"]
            if not any(
                normalize_text(term) != normalize_text(other)
                and normalize_text(term) in normalize_text(other)
                for other in hit["aliases"]
            )
        ]
        alias_norms = {normalize_text(term) for term in matched_aliases}
        matched_phrases = [
            term for term in hit["phrases"]
            if normalize_text(term) not in alias_norms
            and not any(
                normalize_text(term) != normalize_text(other)
                and normalize_text(term) in normalize_text(other)
                for other in hit["phrases"] + matched_aliases
            )
            and not any(
                normalize_text(term) != other_alias
                and normalize_text(term) in other_alias
                for other_alias in other_specific_aliases
            )
        ]
        matched = list(dict.fromkeys(matched_aliases + matched_phrases))
        score = len(matched_phrases) + 2 * len(matched_aliases)
        distinctive_alias_match = bool(matched_aliases)
        if matched:
            results.append({
                "id": pid,
                "name": profile["name"],
                "axis": profile.get("axis", "site_domain"),
                "score": score,
                "matched_terms": matched,
                "matched_aliases": matched_aliases,
                "distinctive_alias_match": distinctive_alias_match,
                "visual_direction": profile["visual_direction"],
                "prompt_cues": profile.get("prompt_cues", []),
                "material_roles": profile["material_roles"],
                "plant_roles": profile.get("plant_roles", {}),
                "material_visual_notes": profile.get("material_visual_notes", {}),
                "prompt": profile["prompt"],
            })
    results.sort(key=lambda row: (-row["score"], row["id"]))
    minimum = int(data.get("matching", {}).get("minimum_score", 2))
    qualified = [
        row for row in results
        if row["score"] >= minimum or row["distinctive_alias_match"]
    ]
    return {
        "matches": qualified[:max(4, int(data.get("matching", {}).get("return_top", 3)))],
        "excluded_profiles": sorted(set(excluded_profiles)),
        "explicit_mix": has_explicit_mix(user_text),
    }


def match_styles(user_text, data):
    return analyze_text_preferences(user_text, data)["matches"]


def build_combined_prompt(profiles):
    if len(profiles) < 2:
        return profiles[0]["prompt"] if profiles else None
    primary, secondary = profiles[0], profiles[1]
    return (
        f"[主基调：{primary['name']}] {primary['prompt']}\n"
        f"[局部融合方向：{secondary['name']}] 在保持主基调画幅关系与 CAD 几何不变的前提下，吸收“{secondary['name']}”的视觉表达要点：{secondary['visual_direction']}"
    )


def _pick_dual_axis(matches, by_id):
    domain = next((m for m in matches if by_id.get(m["id"], {}).get("axis") == "site_domain"), None)
    medium = next((m for m in matches if by_id.get(m["id"], {}).get("axis") == "render_medium"), None)
    return domain, medium


def build_replication_recipe(
    data,
    text_matches,
    image_matches,
    excluded_profiles,
    features,
    image_screening,
    *,
    style_text="",
    requested_strategy=None,
    secondary_strategy=None,
    brand_colors=None,
    forbidden_colors=None,
    reference_roles=None,
    preset_id=None,
    composition_guidance=None,
    subject_guidance=None,
    conflict_resolutions=None,
    text_density="normal",
):
    """Fuse text and reference-image analysis into a structured Photoshop replication recipe."""
    by_id = {p["id"]: p for p in data["profiles"]}
    filtered_image = [row for row in image_matches if row["id"] not in set(excluded_profiles)]

    chosen_id = None
    domain_id = None
    medium_id = None
    fusion_mode = "no_match"
    if preset_id:
        chosen_id = preset_id
        fusion_mode = "selected_preset"
    elif text_matches and filtered_image:
        text_ids = [r["id"] for r in text_matches]
        img_ids = [r["id"] for r in filtered_image]
        if text_ids[0] in img_ids:
            chosen_id = text_ids[0]
            fusion_mode = "text_and_image_aligned"
        elif img_ids[0] in text_ids and text_matches[0]["score"] <= 3:
            chosen_id = img_ids[0]
            fusion_mode = "text_and_image_aligned"
        else:
            chosen_id = text_ids[0]
            fusion_mode = "text_overrides_image"
        t_dom, t_med = _pick_dual_axis(text_matches, by_id)
        i_dom, i_med = _pick_dual_axis(filtered_image, by_id)
        domain_id = (t_dom or i_dom)["id"] if (t_dom or i_dom) else None
        medium_id = (t_med or i_med)["id"] if (t_med or i_med) else None
    elif text_matches:
        chosen_id = text_matches[0]["id"]
        fusion_mode = "text_only"
        t_dom, t_med = _pick_dual_axis(text_matches, by_id)
        domain_id = t_dom["id"] if t_dom else None
        medium_id = t_med["id"] if t_med else None
    elif filtered_image:
        chosen_id = filtered_image[0]["id"]
        fusion_mode = "image_only"
        i_dom, i_med = _pick_dual_axis(filtered_image, by_id)
        domain_id = i_dom["id"] if i_dom else None
        medium_id = i_med["id"] if i_med else None

    if chosen_id is None or chosen_id not in by_id:
        return None

    dual_axis = bool(domain_id and medium_id and domain_id != medium_id)
    domain_profile = by_id[domain_id] if domain_id in by_id else None
    medium_profile = by_id[medium_id] if medium_id in by_id else None
    profile = by_id[chosen_id]
    # In dual-axis mode, render_medium governs render_preset/plant style/Photoshop treatment while site_domain supplies site material semantics & reference cases.
    render_owner = medium_profile if dual_axis else profile
    domain_owner = domain_profile if dual_axis else profile
    preset = dict(render_owner.get("render_preset") or {})
    merged_materials = dict(domain_owner.get("material_roles") or {})
    if dual_axis:
        for role, mats in (medium_profile.get("material_roles") or {}).items():
            merged_materials[role] = mats
    plant_roles = dict(render_owner.get("plant_roles") or {})
    mooool_refs = list(dict.fromkeys(
        (domain_owner.get("mooool_reference_cases") or [])
        + (render_owner.get("mooool_reference_cases") or [])
    ))
    palette_defaults = {key: preset.get(key) for key in PALETTE_ROLE_TO_RECIPE_KEY.values()}
    palette_defaults["warm_paving_hex"] = preset.get("paving_hex")
    target_palette = {
        key: {"active_hex": value, "source": "profile_preset", "profile_default_hex": value}
        for key, value in palette_defaults.items()
    }

    provenance_map = {}
    role_hex_input = {}
    for role, target_key in PALETTE_ROLE_TO_RECIPE_KEY.items():
        entry = target_palette.get(target_key) or {}
        if entry.get("active_hex"):
            role_hex_input[role] = entry["active_hex"]
            provenance_map[role] = "recommended_preset"

    aesthetic_plan = build_aesthetic_plan(
        style_text=style_text,
        base_profile_id=render_owner["id"],
        base_profile_name=render_owner.get("name"),
        render_medium=preset.get("texture_mode", "realistic_tile"),
        palette_hex_map=role_hex_input,
        provenance_map=provenance_map,
        requested_strategy=requested_strategy,
        secondary_strategy=secondary_strategy,
        brand_colors=brand_colors,
        forbidden_colors=forbidden_colors,
        reference_roles=reference_roles,
        linework_hex=DEFAULT_LINEWORK,
        text_density=text_density,
        composition_guidance=composition_guidance,
        subject_guidance=subject_guidance,
        conflict_resolutions=conflict_resolutions,
    )
    if composition_guidance:
        aesthetic_plan["composition_guidance"] = composition_guidance
    if subject_guidance:
        aesthetic_plan["subject_guidance"] = subject_guidance
    if conflict_resolutions:
        aesthetic_plan["reference_conflict_resolutions"] = list(conflict_resolutions)

    # Sync hard-constrained or forbidden-adjusted colors back into target_palette before building surface overrides.
    adjusted_roles = {row["role"] for row in aesthetic_plan["hard_constraints"].get("forbidden_adjustments", [])}
    for row in aesthetic_plan["color_roles"]:
        target_key = PALETTE_ROLE_TO_RECIPE_KEY.get(row["role"])
        if target_key and target_key in target_palette:
            target_palette[target_key]["active_hex"] = row["hex"]
            if row["provenance"] == "user_constraint":
                target_palette[target_key]["source"] = "user_constraint"
            elif row["role"] in adjusted_roles:
                target_palette[target_key]["source"] = "forbidden_adjusted"
            target_palette[target_key]["area_budget_pct"] = row["area_budget_pct"]
    if "warm_paving_hex" in target_palette:
        locked_brands = aesthetic_plan["hard_constraints"].get("brand_colors") or {}
        if "paving" in locked_brands:
            target_palette["warm_paving_hex"]["active_hex"] = target_palette["paving_hex"]["active_hex"]
            target_palette["warm_paving_hex"]["source"] = "user_constraint"
        elif forbidden_colors:
            warm_hex = target_palette["warm_paving_hex"].get("active_hex")
            if warm_hex and matches_forbidden(warm_hex, forbidden_colors):
                paving_hex = target_palette["paving_hex"]["active_hex"]
                safe_warm = (
                    paving_hex
                    if not matches_forbidden(paving_hex, forbidden_colors)
                    else shift_away_from_forbidden(warm_hex, forbidden_colors, "paving")
                )
                target_palette["warm_paving_hex"]["active_hex"] = safe_warm
                target_palette["warm_paving_hex"]["source"] = "forbidden_adjusted"

    shadow_opacity = float(preset.get("shadow_opacity", 0.36))
    shadow_blur_px = float(preset.get("shadow_blur_px", 2.4))
    shadow_offset = list(preset.get("shadow_offset_ratio", [-0.36, 0.50]))
    linework_scale = float(preset.get("linework_weight_scale", 1.0))

    op_lo, op_hi = (preset.get("surface_opacity_range") or [0.40, 0.78])[:2]
    texture_mode = preset.get("texture_mode", "realistic_tile")
    cast_alpha = int(np.clip(round(shadow_opacity * 255), 32, 165))
    contact_alpha = int(np.clip(round(shadow_opacity * 155), 20, 110))
    shadow_preset = {
        "shadow_opacity": shadow_opacity,
        "cast_offset_ratio": shadow_offset,
        "contact_offset_ratio": [round(shadow_offset[0] * 0.22, 3), round(shadow_offset[1] * 0.28, 3)],
        "cast_alpha": cast_alpha,
        "contact_alpha": contact_alpha,
        "cast_blur_px": shadow_blur_px,
        "contact_blur_px": round(shadow_blur_px * 1.25, 2),
        "cast_color_hex": "1B2228" if render_owner["id"] == "luminous-nightscape" else "2B3A1E",
        "contact_color_hex": "242D35" if render_owner["id"] == "luminous-nightscape" else "26361A",
        "blend_mode": "multiply",
    }
    surface_palette_overrides = {
        "site": {"tone": target_palette["site_base_hex"]["active_hex"], "opacity": round(float(op_lo), 2), "contrast": 0.75},
        "fields_primary": {"tone": target_palette["site_base_hex"]["active_hex"], "opacity": round(float((op_lo + op_hi) * 0.5), 2), "contrast": 0.95},
        "fields_shade": {"tone": target_palette["planting_hex"]["active_hex"], "opacity": round(float(op_hi), 2), "contrast": 1.1},
        "planting": {"tone": target_palette["planting_hex"]["active_hex"], "opacity": round(float(op_hi), 2), "contrast": 1.12},
        "paving_sand": {"tone": target_palette["warm_paving_hex"]["active_hex"], "opacity": round(float((op_lo + op_hi) * 0.48), 2), "contrast": 0.88},
        "paving_stone": {"tone": target_palette["paving_hex"]["active_hex"], "opacity": round(float((op_lo + op_hi) * 0.55), 2), "contrast": 1.05},
        "water": {"tone": target_palette["water_hex"]["active_hex"], "opacity": round(float((op_lo + op_hi) * 0.52), 2), "contrast": 0.9},
    }
    plant_style_lock = {
        "preferred_visual_style": plant_roles.get("preferred_visual_style", "realistic_single_crown"),
        "allow_stylized_crowns": False,
        "small_crowns": list(plant_roles.get("small_crowns", [])),
        "large_crowns": list(plant_roles.get("large_crowns", [])),
        "softened_realistic_crowns": plant_roles.get("softened_realistic_crowns"),
    }

    return {
        "base_profile_id": profile["id"],
        "base_profile_name": profile["name"],
        "north_arrow": preset_info(render_owner['id']),
        "surface_finish": finish_info(render_owner['id']),
        "axis_composition": {
            "mode": "dual_axis" if dual_axis else "single_axis",
            "site_domain": domain_id,
            "render_medium": medium_id,
            "texture_mode": texture_mode,
        },
        "fusion_mode": fusion_mode,
        "target_palette": target_palette,
        "material_roles": merged_materials,
        "verified_material_bindings": merged_materials,
        "plant_roles": plant_roles,
        "plant_style_lock": plant_style_lock,
        "shadow_preset": shadow_preset,
        "surface_palette_overrides": surface_palette_overrides,
        "shadow_and_linework": {
            "shadow_opacity": shadow_opacity,
            "shadow_blur_px": shadow_blur_px,
            "shadow_offset_ratio": shadow_offset,
            "linework_tint_hex": DEFAULT_LINEWORK,
            "linework_weight_scale": linework_scale,
            "surface_opacity_range": [op_lo, op_hi],
        },
        "aesthetic_system": aesthetic_plan,
        "prompt_cues": list(dict.fromkeys((domain_owner.get("prompt_cues") or []) + (render_owner.get("prompt_cues") or []))),
        "photoshop_steps": preset.get("photoshop_steps", []),
        "mooool_reference_cases": mooool_refs,
        "cad_geometry_guardrails": [
            "固定 CAD 道路连通、出入口、建筑轮廓、水岸边界与乔木圆心坐标，按选定预设和素材绘制",
            "植物素材必须满足 assets.json 中 single_tree_usable=true，非刻意图解风时不混入白线叠加树冠",
            "大面铺装与种植地被禁止绑定 materials.json 中 avoid_for_large_fill=true 的贴图",
        ],
    }


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("style_text", nargs="?", help="Style description or visual traits observed in the reference image")
    parser.add_argument("--image", type=Path, help="Visual reference for matching an existing style preset")
    parser.add_argument("--profiles", type=Path, default=Path(__file__).parents[1] / "references" / "style-profiles.json")
    parser.add_argument("--recipe-out", type=Path, default=None, help="Optional JSON path to save the structured replication recipe")
    parser.add_argument("--scale",type=float,help="Print denominator for the original CASE material list")
    parser.add_argument("--case",choices=("one","two","three","native"),help="Check the source column without switching boards")
    parser.add_argument(
        "--color-strategy",
        choices=("auto", "accent_driven", "theme_driven", "analogous_driven", "complementary_driven", "custom_constrained"),
        default="auto",
        help="Decoupled color strategy (A accent / B theme / C analogous / D complementary / custom_constrained)",
    )
    parser.add_argument(
        "--secondary-strategy",
        choices=("accent_driven", "theme_driven", "analogous_driven", "complementary_driven"),
        default=None,
        help="Optional local secondary color strategy",
    )
    parser.add_argument(
        "--brand-color",
        action="append",
        default=[],
        help="Hard-constraint color as role=HEX (e.g. site_base=#244B3C or accent=#C85A32); repeatable",
    )
    parser.add_argument(
        "--forbid-color",
        action="append",
        default=[],
        help="Forbidden hex or color family (e.g. orange, purple, #FF6600); repeatable",
    )
    parser.add_argument(
        "--ref-image",
        action="append",
        default=[],
        help="Role-assigned reference image as role=path (palette/composition/subject/style_material/brand_asset); repeatable",
    )
    parser.add_argument(
        "--text-density",
        choices=("normal", "high"),
        default="normal",
        help="Annotation/typography density signal for strategy routing",
    )
    args = parser.parse_args()
    if args.case and args.scale is None:
        parser.error("--case needs --scale")
    if not args.style_text and not args.image and not args.ref_image:
        parser.error("provide style text, --image, --ref-image, or a combination")
    data = load_profiles(args.profiles)
    analysis = analyze_text_preferences(args.style_text or "", data)
    matches = analysis["matches"]
    query = normalize_text(args.style_text or "")
    selected_preset = next((
        profile for profile in data["profiles"]
        if query in [normalize_text(name) for name in (profile['id'],profile['name'],*profile.get('aliases',[]))]
    ), None)
    if selected_preset:
        matches = [{"id": selected_preset["id"], "name": selected_preset["name"], "score": 10}]
    image_matches = []
    image_screening = None
    features = None
    palette_features = None
    palette_screening = None
    reference_roles = []
    composition_guidance = None
    subject_guidance = None
    conflict_resolutions = []
    try:
        brand_colors = parse_brand_colors(args.brand_color)
        forbidden_colors = parse_forbidden_colors(args.forbid_color)
        ref_entries = parse_ref_image_args(args.image, args.ref_image)
    except ValueError as exc:
        parser.error(str(exc))
    if ref_entries:
        try:
            resolved_refs = resolve_reference_roles(
                ref_entries,
                image_features,
                match_image_styles,
                screen_reference_image,
                data,
            )
        except FileNotFoundError as exc:
            parser.error(str(exc))
        reference_roles = resolved_refs["records"]
        palette_features = resolved_refs["palette_features"]
        palette_screening = resolved_refs["palette_screening"]
        composition_guidance = resolved_refs["composition_guidance"]
        subject_guidance = resolved_refs["subject_guidance"]
        conflict_resolutions = resolved_refs["conflict_resolutions"]
        features = resolved_refs["style_features"] or palette_features
        image_screening = resolved_refs["style_screening"] or palette_screening
        image_matches = resolved_refs["style_matches"]
        if not image_matches and palette_features is not None and not matches:
            image_matches = match_image_styles(palette_features, data)
    explicit_mix = analysis["explicit_mix"]
    recipe = build_replication_recipe(
        data,
        matches,
        image_matches,
        analysis["excluded_profiles"],
        features,
        image_screening,
        style_text=args.style_text or "",
        requested_strategy=args.color_strategy,
        secondary_strategy=args.secondary_strategy,
        brand_colors=brand_colors,
        forbidden_colors=forbidden_colors,
        reference_roles=reference_roles,
        preset_id=selected_preset["id"] if selected_preset else None,
        composition_guidance=composition_guidance,
        subject_guidance=subject_guidance,
        conflict_resolutions=conflict_resolutions,
        text_density=args.text_density,
    )
    axis_comp = (recipe or {}).get("axis_composition") or {}
    if recipe and (args.scale is not None or data.get('version')==5):
        from style_asset_cases import bind_source_case_recipe, select_case
        selection=select_case(axis_comp.get("render_medium") or recipe["base_profile_id"],args.scale,args.case)
        recipe["asset_case_override"] = args.case
        bind_source_case_recipe(recipe,selection)
    if axis_comp.get("mode") == "dual_axis":
        combination = [axis_comp["site_domain"], axis_comp["render_medium"]]
    elif explicit_mix and len(matches) > 1:
        combination = [row["id"] for row in matches[:2]]
    else:
        combination = []
    combined_profiles = match_to_profiles(combination, data)
    if args.recipe_out is not None and recipe is not None:
        args.recipe_out.parent.mkdir(parents=True, exist_ok=True)
        args.recipe_out.write_text(json.dumps(recipe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    result = {
        "input": args.style_text,
        "matched_profiles": matches,
        "excluded_profiles": analysis["excluded_profiles"],
        "reference_image_features": features,
        "reference_image_status": image_screening["status"] if image_screening else None,
        "reference_image_warnings": image_screening["warnings"] if image_screening else [],
        "reference_image_suggestions": image_matches,
        "reference_image_roles": reference_roles,
        "style_combination": combination,
        "combined_style_prompt": build_combined_prompt(combined_profiles) if combination else None,
        "replication_recipe": recipe,
        "next_step": (
            f"Review the original {recipe['source_case']['id']} board and its PSD layers against CAD object semantics."
            if recipe is not None and recipe.get("source_case")
            else "Review the recipe against the supplied reference image and CAD object semantics before rendering."
            if recipe is not None
            else data["matching"]["no_match_action"]
        ),
        "scope": data["scope"],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

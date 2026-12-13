"""Aesthetic strategy routing, WCAG contrast auditing, reference-role splitting, and 100-point board review."""
from __future__ import annotations

import argparse
import colorsys
from collections import Counter
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from _io_utils import configure_utf8_stdio

SKILL_ROOT = Path(__file__).resolve().parents[1]
STRATEGIES_PATH = SKILL_ROOT / "references" / "aesthetic-strategies.json"

ROLE_LABELS_ZH = {
    "paper_bg": "纸面与周边底色",
    "site_base": "主场地草地基调",
    "paving": "主景与道路铺装",
    "planting": "乔灌种植与林缘",
    "water": "水体与滨岸",
    "accent": "稀缺点景与强调",
    "structure_ink": "图名标注与结构线",
}

ROLE_ALIASES = {
    "paper": "paper_bg",
    "paper_bg": "paper_bg",
    "paper_bg_hex": "paper_bg",
    "bg": "paper_bg",
    "background": "paper_bg",
    "site": "site_base",
    "site_base": "site_base",
    "site_base_hex": "site_base",
    "primary": "site_base",
    "main": "site_base",
    "lawn": "site_base",
    "paving": "paving",
    "paving_hex": "paving",
    "stone": "paving",
    "hardscape": "paving",
    "warm_paving": "warm_paving",
    "warm_paving_hex": "warm_paving",
    "planting": "planting",
    "planting_hex": "planting",
    "tree": "planting",
    "trees": "planting",
    "water": "water",
    "water_hex": "water",
    "accent": "accent",
    "accent_hex": "accent",
    "highlight": "accent",
    "ink": "structure_ink",
    "text": "structure_ink",
    "structure_ink": "structure_ink",
    "linework": "structure_ink",
}

PALETTE_ROLE_TO_RECIPE_KEY = {
    "paper_bg": "paper_bg_hex",
    "site_base": "site_base_hex",
    "paving": "paving_hex",
    "warm_paving": "warm_paving_hex",
    "planting": "planting_hex",
    "water": "water_hex",
    "accent": "accent_hex",
}


def load_aesthetic_config(path: Path | None = None) -> dict:
    target = path or STRATEGIES_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def normalize_hex(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Expected hex color string, got {type(value).__name__}")
    cleaned = value.strip().lstrip("#").upper()
    if len(cleaned) == 3 and all(ch in "0123456789ABCDEF" for ch in cleaned):
        cleaned = "".join(ch * 2 for ch in cleaned)
    if len(cleaned) != 6 or any(ch not in "0123456789ABCDEF" for ch in cleaned):
        raise ValueError(f"Invalid 6-digit hex color: {value!r}")
    return cleaned


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = normalize_hex(hex_color)
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    return "".join(f"{int(round(min(255, max(0, ch)))):02X}" for ch in rgb)


def hex_to_hsv_deg(hex_color: str) -> tuple[float, float, float]:
    r, g, b = hex_to_rgb(hex_color)
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    return (round(h * 360.0, 2), round(s, 4), round(v, 4))


def _linearize_channel(channel_8bit: int) -> float:
    srgb = channel_8bit / 255.0
    if srgb <= 0.04045:
        return srgb / 12.92
    return ((srgb + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    r, g, b = hex_to_rgb(hex_color)
    return (
        0.2126 * _linearize_channel(r)
        + 0.7152 * _linearize_channel(g)
        + 0.0722 * _linearize_channel(b)
    )


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return round((hi + 0.05) / (lo + 0.05), 2)


def hue_distance_deg(h1: float, h2: float) -> float:
    diff = abs(h1 - h2) % 360.0
    return min(diff, 360.0 - diff)


def rgb_distance(hex_a: str, hex_b: str) -> float:
    ra, ga, ba = hex_to_rgb(hex_a)
    rb, gb, bb = hex_to_rgb(hex_b)
    return math.sqrt((ra - rb) ** 2 + (ga - gb) ** 2 + (ba - bb) ** 2)


def color_temperature(hex_color: str) -> str:
    hue, sat, _ = hex_to_hsv_deg(hex_color)
    if sat < 0.09:
        return "neutral"
    if hue <= 72.0 or hue >= 315.0:
        return "warm"
    if 160.0 <= hue <= 265.0:
        return "cool"
    if 72.0 < hue < 160.0:
        return "botanical_warm" if hue < 110.0 else "botanical_cool"
    return "cool"


def color_family(hex_color: str, config: dict | None = None) -> str:
    cfg = config or load_aesthetic_config()
    hue, sat, _ = hex_to_hsv_deg(hex_color)
    if sat < 0.12:
        return "neutral"
    for family, ranges in cfg["color_families"].items():
        for lo, hi in ranges:
            if lo <= hue <= hi:
                return family
    return "neutral"


def parse_brand_colors(raw_items: list[str] | dict[str, str] | None) -> dict[str, str]:
    if not raw_items:
        return {}
    parsed: dict[str, str] = {}
    if isinstance(raw_items, dict):
        entries = list(raw_items.items())
    else:
        entries = []
        for item in raw_items:
            text = str(item).strip()
            if not text:
                continue
            if "=" in text:
                key, val = text.split("=", 1)
            elif ":" in text:
                key, val = text.split(":", 1)
            else:
                key, val = "accent", text
            entries.append((key, val))
    for raw_key, raw_val in entries:
        role = ROLE_ALIASES.get(str(raw_key).strip().lower())
        if not role:
            valid = ", ".join(sorted(ROLE_LABELS_ZH))
            raise ValueError(f"Unknown brand color role {raw_key!r}. Supported roles: {valid}")
        parsed[role] = normalize_hex(str(raw_val))
    return parsed


def parse_forbidden_colors(raw_items: list[str] | None, config: dict | None = None) -> list[dict]:
    if not raw_items:
        return []
    cfg = config or load_aesthetic_config()
    families = set(cfg["color_families"])
    aliases = cfg.get("color_family_aliases", {})
    parsed = []
    for item in raw_items:
        text = str(item).strip()
        if not text:
            continue
        lowered = text.lower()
        if lowered in families:
            parsed.append({"kind": "family", "value": lowered, "raw": text})
            continue
        if text in aliases:
            parsed.append({"kind": "family", "value": aliases[text], "raw": text})
            continue
        if lowered in aliases:
            parsed.append({"kind": "family", "value": aliases[lowered], "raw": text})
            continue
        try:
            cleaned = normalize_hex(text)
            parsed.append({"kind": "hex", "value": cleaned, "raw": text})
        except ValueError as exc:
            raise ValueError(
                f"Unsupported forbidden color {text!r}. Use a 6-digit hex or family name ({', '.join(sorted(families))})."
            ) from exc
    return parsed


def matches_forbidden(hex_color: str, forbidden_specs: list[dict], config: dict | None = None) -> dict | None:
    if not forbidden_specs:
        return None
    cfg = config or load_aesthetic_config()
    cleaned = normalize_hex(hex_color)
    fam = color_family(cleaned, cfg)
    h1, s1, _ = hex_to_hsv_deg(cleaned)
    for spec in forbidden_specs:
        if spec["kind"] == "family" and fam == spec["value"]:
            return spec
        if spec["kind"] == "hex":
            target = spec["value"]
            dist = rgb_distance(cleaned, target)
            h2, s2, _ = hex_to_hsv_deg(target)
            if dist <= 36.0:
                return spec
            if s1 >= 0.18 and s2 >= 0.18 and hue_distance_deg(h1, h2) <= 18.0 and dist <= 72.0:
                return spec
    return None


def shift_away_from_forbidden(hex_color: str, forbidden_specs: list[dict], role: str, config: dict | None = None) -> str:
    cfg = config or load_aesthetic_config()
    cleaned = normalize_hex(hex_color)
    if not matches_forbidden(cleaned, forbidden_specs, cfg):
        return cleaned
    h_deg, sat, val = hex_to_hsv_deg(cleaned)
    # First try shifting hue along safe landscape offsets for accents/water/planting, then fall back to calm neutral.
    hue_offsets = [150, -150, 95, -95, 60, -60, 180] if role in ("accent", "water", "planting") else [45, -45, 90, -90]
    target_sat = min(sat, 0.36 if role == "accent" else 0.24)
    for offset in hue_offsets:
        cand_h = ((h_deg + offset) % 360.0) / 360.0
        r, g, b = colorsys.hsv_to_rgb(cand_h, target_sat, val)
        cand = rgb_to_hex((r * 255.0, g * 255.0, b * 255.0))
        if not matches_forbidden(cand, forbidden_specs, cfg):
            return cand
    # Neutral stone fallback preserving luminance band.
    neutral_v = min(0.88, max(0.22, val))
    r, g, b = colorsys.hsv_to_rgb(0.11, 0.05, neutral_v)
    return rgb_to_hex((r * 255.0, g * 255.0, b * 255.0))


def select_accessible_ink(
    bg_hex: str,
    preferred_hex: str | None = None,
    *,
    min_ratio: float = 4.5,
    kind: str = "ink",
    config: dict | None = None,
) -> dict:
    cfg = config or load_aesthetic_config()
    bg = normalize_hex(bg_hex)
    rules = cfg["contrast_rules"]
    if preferred_hex:
        pref = normalize_hex(preferred_hex)
        pref_ratio = contrast_ratio(pref, bg)
        if pref_ratio >= min_ratio:
            return {
                "hex": pref,
                "ratio": pref_ratio,
                "adjusted": False,
                "preferred_hex": pref,
                "preferred_ratio": pref_ratio,
                "min_ratio": min_ratio,
                "backing_card_hex": None,
            }
    else:
        pref = None
        pref_ratio = None

    bg_luma = relative_luminance(bg)
    if kind == "muted":
        primary_pool = rules["light_muted_candidates"] if bg_luma < 0.28 else rules["dark_muted_candidates"]
        secondary_pool = rules["light_ink_candidates"] if bg_luma < 0.28 else rules["dark_ink_candidates"]
        opposite_pool = rules["dark_ink_candidates"] if bg_luma < 0.28 else rules["light_ink_candidates"]
    else:
        primary_pool = rules["light_ink_candidates"] if bg_luma < 0.28 else rules["dark_ink_candidates"]
        secondary_pool = rules["dark_ink_candidates"] if bg_luma < 0.28 else rules["light_ink_candidates"]
        opposite_pool = []

    candidates = list(dict.fromkeys([*primary_pool, *secondary_pool, *opposite_pool, "FFFFFF", "11161A", "000000"]))
    chosen = None
    chosen_ratio = 0.0
    for cand in candidates:
        ratio = contrast_ratio(cand, bg)
        if ratio >= min_ratio:
            chosen = normalize_hex(cand)
            chosen_ratio = ratio
            break
    if chosen is None:
        best = max(candidates, key=lambda c: contrast_ratio(c, bg))
        chosen = normalize_hex(best)
        chosen_ratio = contrast_ratio(chosen, bg)

    backing = "F7F7F3" if bg_luma < 0.28 else "1E2824"
    return {
        "hex": chosen,
        "ratio": chosen_ratio,
        "adjusted": pref != chosen,
        "preferred_hex": pref,
        "preferred_ratio": pref_ratio,
        "min_ratio": min_ratio,
        "backing_card_hex": backing if pref and pref != chosen else None,
    }


def ensure_accessible_accent_text(
    accent_hex: str,
    bg_hex: str,
    *,
    min_ratio: float = 3.5,
    forbidden_specs: list[dict] | None = None,
    config: dict | None = None,
) -> dict:
    """Preserve accent hue while adjusting value when accent text falls below display contrast."""
    orig = normalize_hex(accent_hex)
    bg = normalize_hex(bg_hex)
    orig_ratio = contrast_ratio(orig, bg)
    if orig_ratio >= min_ratio:
        return {
            "hex": orig,
            "ratio": orig_ratio,
            "adjusted": False,
            "original_hex": orig,
            "original_ratio": orig_ratio,
            "min_ratio": min_ratio,
        }
    h_deg, sat, val = hex_to_hsv_deg(orig)
    dark_bg = relative_luminance(bg) < 0.28
    for step in range(1, 32):
        frac = step / 32.0
        cand_v = min(0.98, val + (0.98 - val) * frac) if dark_bg else max(0.14, val * (1.0 - frac * 0.78))
        cand_s = max(0.18, sat * (1.0 - frac * 0.25)) if dark_bg else min(0.75, sat + (0.65 - sat) * frac * 0.35)
        r, g, b = colorsys.hsv_to_rgb((h_deg % 360.0) / 360.0, max(0.0, min(1.0, cand_s)), cand_v)
        cand = rgb_to_hex((r * 255.0, g * 255.0, b * 255.0))
        if forbidden_specs and matches_forbidden(cand, forbidden_specs, config):
            continue
        ratio = contrast_ratio(cand, bg)
        if ratio >= min_ratio:
            return {
                "hex": cand,
                "ratio": ratio,
                "adjusted": True,
                "original_hex": orig,
                "original_ratio": orig_ratio,
                "min_ratio": min_ratio,
            }
    fallback = select_accessible_ink(bg, orig, min_ratio=min_ratio, kind="ink", config=config)
    return {
        "hex": fallback["hex"],
        "ratio": fallback["ratio"],
        "adjusted": fallback["hex"] != orig,
        "original_hex": orig,
        "original_ratio": orig_ratio,
        "min_ratio": min_ratio,
    }


def audit_palette_contrast(
    palette_roles: dict[str, str],
    *,
    ink_hex: str,
    muted_hex: str,
    accent_text_hex: str | None = None,
    linework_hex: str = "FFFFFF",
    config: dict | None = None,
) -> dict:
    cfg = config or load_aesthetic_config()
    rules = cfg["contrast_rules"]
    paper = normalize_hex(palette_roles.get("paper_bg", "F7F7F3"))
    site = normalize_hex(palette_roles.get("site_base", "C6D1B0"))
    paving = normalize_hex(palette_roles.get("paving", "DDD6C7"))
    planting = normalize_hex(palette_roles.get("planting", "6B8151"))
    water = normalize_hex(palette_roles.get("water", "9BB7C1"))
    accent = normalize_hex(palette_roles.get("accent", "B77C5B"))
    ink = normalize_hex(ink_hex)
    muted = normalize_hex(muted_hex)
    line = normalize_hex(linework_hex)

    body_min = float(rules["body_text_min"])
    title_min = float(rules["display_title_min"])
    min_luma_gap = float(rules["subject_ground_min_delta_luma"])
    pref_luma_gap = float(rules["subject_ground_preferred_delta_luma"])

    title_ratio = contrast_ratio(ink, paper)
    body_ratio = contrast_ratio(ink, paper)
    muted_ratio = contrast_ratio(muted, paper)
    accent_paper_ratio = contrast_ratio(accent, paper)
    accent_text = normalize_hex(accent_text_hex) if accent_text_hex else None
    accent_text_ratio = contrast_ratio(accent_text, paper) if accent_text else None
    line_site_ratio = contrast_ratio(line, site)
    line_paving_ratio = contrast_ratio(line, paving)

    paving_site_delta = round(abs(relative_luminance(paving) - relative_luminance(site)), 4)
    planting_site_delta = round(abs(relative_luminance(planting) - relative_luminance(site)), 4)
    water_site_delta = round(abs(relative_luminance(water) - relative_luminance(site)), 4)
    paving_site_temp_split = color_temperature(paving) != color_temperature(site)
    water_site_temp_split = color_temperature(water) != color_temperature(site)
    paving_site_hue_gap = round(hue_distance_deg(hex_to_hsv_deg(paving)[0], hex_to_hsv_deg(site)[0]), 1)
    paving_site_rgb_dist = round(rgb_distance(paving, site), 1)

    if paving_site_delta >= min_luma_gap or (paving_site_temp_split and paving_site_delta >= 0.04) or paving_site_rgb_dist >= 34.0:
        paving_sep_status = "pass"
    elif paving_site_delta < 0.03 and paving_site_rgb_dist < 22.0 and not (paving_site_temp_split and paving_site_hue_gap >= 25.0):
        paving_sep_status = "fail"
    else:
        paving_sep_status = "warn"
    water_separated = water_site_delta >= min_luma_gap or water_site_temp_split

    pairs = {
        "title_on_paper": {
            "fg": ink,
            "bg": paper,
            "ratio": title_ratio,
            "threshold": title_min,
            "status": "pass" if title_ratio >= title_min else "fail",
        },
        "body_on_paper": {
            "fg": ink,
            "bg": paper,
            "ratio": body_ratio,
            "threshold": body_min,
            "status": "pass" if body_ratio >= body_min else "fail",
        },
        "muted_on_paper": {
            "fg": muted,
            "bg": paper,
            "ratio": muted_ratio,
            "threshold": body_min,
            "status": "pass" if muted_ratio >= body_min else ("warn" if muted_ratio >= title_min else "fail"),
        },
        "accent_on_paper": {
            "fg": accent,
            "bg": paper,
            "ratio": accent_paper_ratio,
            "threshold": title_min,
            "status": "pass" if accent_paper_ratio >= title_min else "warn",
            "note": "适合小字" if accent_paper_ratio >= body_min else ("仅适合大字或色块点缀" if accent_paper_ratio >= title_min else "避免用强调色直接排小字，优先改为色块或配深色底板"),
        },
        "linework_on_site": {
            "fg": line,
            "bg": site,
            "ratio": line_site_ratio,
            "threshold": float(rules["linework_surface_min"]),
            "status": "pass" if line_site_ratio >= float(rules["linework_surface_min"]) else "warn",
        },
        "linework_on_paving": {
            "fg": line,
            "bg": paving,
            "ratio": line_paving_ratio,
            "threshold": float(rules["linework_surface_min"]),
            "status": "pass" if line_paving_ratio >= float(rules["linework_surface_min"]) else "warn",
        },
    }
    if accent_text is not None and accent_text_ratio is not None:
        pairs["accent_text_on_paper"] = {
            "fg": accent_text,
            "bg": paper,
            "ratio": accent_text_ratio,
            "threshold": title_min,
            "status": "pass" if accent_text_ratio >= title_min else "fail",
        }

    separation = {
        "paving_vs_site": {
            "paving": paving,
            "site_base": site,
            "delta_luminance": paving_site_delta,
            "preferred_delta": pref_luma_gap,
            "temperature_split": paving_site_temp_split,
            "hue_gap_deg": paving_site_hue_gap,
            "rgb_distance": paving_site_rgb_dist,
            "mechanisms": [
                m
                for m, ok in [
                    ("luminance_contrast", paving_site_delta >= min_luma_gap),
                    ("warm_cool_contrast", paving_site_temp_split),
                    ("hue_contrast", paving_site_hue_gap >= 35.0),
                ]
                if ok
            ],
            "status": paving_sep_status,
        },
        "planting_vs_site": {
            "planting": planting,
            "site_base": site,
            "delta_luminance": planting_site_delta,
            "status": "pass" if planting_site_delta >= 0.05 else "warn",
        },
        "water_vs_site": {
            "water": water,
            "site_base": site,
            "delta_luminance": water_site_delta,
            "temperature_split": water_site_temp_split,
            "status": "pass" if water_separated else "warn",
        },
    }

    hard_failures = []
    warnings = []
    remediations = []
    if pairs["title_on_paper"]["status"] == "fail" or pairs["body_on_paper"]["status"] == "fail":
        hard_failures.append(
            f"主文字 {ink} 与纸面底色 {paper} 的 WCAG 对比度为 {body_ratio}:1，低于 {body_min}:1 最低可读线"
        )
        remediations.append("优先切换深墨或高对比浅灰白文字色，或为标题/图例区增加独立对比底板")
    if pairs["muted_on_paper"]["status"] != "pass":
        warnings.append(f"辅助标注文字 {muted} 与纸面 {paper} 对比度为 {muted_ratio}:1，建议提升至 >= {body_min}:1")
        remediations.append("加深或提亮辅助文字色以保证图例刻度与注记清晰可读")
    if "accent_text_on_paper" in pairs and pairs["accent_text_on_paper"]["status"] == "fail":
        hard_failures.append(
            f"强调标号文字 {accent_text} 与纸面底色 {paper} 的 WCAG 对比度为 {accent_text_ratio}:1，低于 {title_min}:1 最低可读线"
        )
        remediations.append("保持强调色相不变并压暗或提亮明度，使放大框标号文字对比度 >= 3.0:1（推荐 >= 3.5:1）")
    if pairs["accent_on_paper"]["status"] != "pass":
        warnings.append(f"强调色 {accent} 与纸面 {paper} 对比度为 {accent_paper_ratio}:1，勿直接用于小字号正文")
    if separation["paving_vs_site"]["status"] == "fail":
        hard_failures.append(
            f"主景铺装 {paving} 与草地基调 {site} 亮度差仅 {paving_site_delta} 且缺少冷暖/色相分离，主景易与底面融合"
        )
        remediations.append("拉开主广场铺装与草地基调的明度差（建议 >= 0.14）或引入明确暖灰/冷绿对比")
    elif separation["paving_vs_site"]["status"] == "warn":
        warnings.append(
            f"主景铺装 {paving} 与草地基调 {site} 亮度差偏温和（{paving_site_delta}），建议适度拉大主广场与相邻草坪明暗反差"
        )
        remediations.append("在保持浅底克制的同时略压暗相邻草坪或提亮主广场石面，使缩略灰度图层次更清晰")
    if pairs["linework_on_site"]["status"] == "warn" and pairs["linework_on_paving"]["status"] == "warn":
        warnings.append(
            f"线稿色 {line} 在草地 {site}（{line_site_ratio}:1）与铺装 {paving}（{line_paving_ratio}:1）上对比偏弱，检查浅底线宽与不透明度"
        )

    return {
        "pairs": pairs,
        "separation": separation,
        "passed": not hard_failures,
        "hard_failures": hard_failures,
        "warnings": warnings,
        "remediations": remediations,
    }


def parse_ref_image_args(single_image: Path | None, ref_image_args: list[str] | None, config: dict | None = None) -> list[dict]:
    cfg = config or load_aesthetic_config()
    valid_roles = set(cfg["reference_roles"])
    entries: list[dict] = []
    if single_image is not None:
        entries.append({"role": "overall", "path": Path(single_image)})
    for raw in ref_image_args or []:
        text = str(raw).strip()
        if not text:
            continue
        role = None
        path_str = None
        if "=" in text:
            left, right = text.split("=", 1)
            if left.strip().lower() in valid_roles:
                role = left.strip().lower()
                path_str = right.strip()
        if role is None:
            for candidate in valid_roles:
                prefix = candidate + ":"
                if text.lower().startswith(prefix):
                    role = candidate
                    path_str = text[len(prefix):].strip()
                    break
        if role is None or not path_str:
            raise ValueError(
                f"Invalid --ref-image {raw!r}. Use role=path where role is one of: {', '.join(sorted(valid_roles))}."
            )
        entries.append({"role": role, "path": Path(path_str)})
    return entries


def resolve_reference_roles(
    ref_entries: list[dict],
    feature_fn,
    match_fn,
    screen_fn,
    data: dict,
    config: dict | None = None,
) -> dict:
    """Evaluate multiple reference images by assigned role without cross-contaminating dimensions."""
    cfg = config or load_aesthetic_config()
    role_defs = cfg["reference_roles"]
    records = []
    palette_features = None
    palette_screening = None
    style_matches: list[dict] = []
    style_features = None
    style_screening = None
    composition_notes: dict | None = None
    subject_notes: dict | None = None
    conflicts: list[str] = []

    for entry in ref_entries:
        role = entry["role"]
        path = Path(entry["path"])
        if not path.is_file():
            raise FileNotFoundError(f"Reference image not found for role {role!r}: {path}")
        feats = feature_fn(path)
        screening = screen_fn(feats)
        matches = match_fn(feats, data)
        role_meta = role_defs.get(role, {
            "label": "综合参考",
            "borrow": ["hue_relations", "render_medium", "composition"],
            "preserve": ["cad_geometry"],
            "priority": 4,
        })
        records.append({
            "role": role,
            "label": role_meta["label"],
            "path": str(path),
            "priority": role_meta["priority"],
            "borrow": list(role_meta["borrow"]),
            "preserve": list(role_meta["preserve"]),
            "screening_status": screening["status"],
            "warnings": list(screening.get("warnings") or []),
            "top_style_suggestions": [m["id"] for m in matches[:2]],
        })
        if role == "overall":
            if palette_features is None:
                palette_features, palette_screening = feats, screening
            if not style_matches:
                style_matches, style_features, style_screening = matches, feats, screening
        elif role == "palette":
            if palette_features is not None:
                conflicts.append(f"配色参考({path.name})优先提供色相与明度关系，用于匹配和校样")
            palette_features, palette_screening = feats, screening
        elif role == "style_material":
            if style_matches:
                conflicts.append(f"风格材质参考({path.name})优先用于匹配表现媒介与材质肌理")
            style_matches, style_features, style_screening = matches, feats, screening
        elif role == "composition":
            composition_notes = {
                "source": str(path),
                "luminance_spread_p10_p90": feats.get("luminance_spread_p10_p90"),
                "neutral_ratio": feats.get("neutral_ratio"),
                "edge_density": feats.get("edge_density"),
                "guidance": "仅借鉴该参考图的明暗对比跨度、主次景阅读顺序与留白节奏，保持当前 CAD 几何与配色不变",
            }
        elif role == "subject":
            subject_notes = {
                "source": str(path),
                "top_style_suggestions": [m["id"] for m in matches[:2]],
                "guidance": "仅借鉴该参考图的主体节点气质与局部设施/植物氛围，不覆盖当前 CAD 几何、总图版式或配色策略",
            }
        elif role == "brand_asset":
            conflicts.append(f"品牌资产参考({path.name})优先级最高（P1），其标识与品牌色不可被风格模板覆盖")

    return {
        "records": records,
        "palette_features": palette_features,
        "palette_screening": palette_screening,
        "style_matches": style_matches,
        "style_features": style_features,
        "style_screening": style_screening,
        "composition_guidance": composition_notes,
        "subject_guidance": subject_notes,
        "conflict_resolutions": conflicts,
    }


def score_color_strategies(
    style_text: str,
    base_profile_id: str | None,
    *,
    text_density: str = "normal",
    config: dict | None = None,
) -> dict:
    cfg = config or load_aesthetic_config()
    text_lower = (style_text or "").lower()
    default_id = cfg["profile_default_strategy"].get(base_profile_id or "", "accent_driven")
    scores = {}
    for sid in ("accent_driven", "theme_driven", "analogous_driven", "complementary_driven"):
        spec = cfg["strategies"][sid]
        hits = [term for term in spec["signal_phrases"] if term.lower() in text_lower]
        signal_score = min(4, len(hits) * 2)
        profile_score = 2 if sid == default_id else 0
        density_score = 1 if (text_density == "high" and sid == "accent_driven") else 0
        total = signal_score + profile_score + density_score
        scores[sid] = {
            "score": total,
            "matched_signals": hits,
            "is_profile_default": sid == default_id,
        }
    ranked = sorted(
        scores.items(),
        key=lambda item: (
            -item[1]["score"],
            0 if item[1]["is_profile_default"] else 1,
            ("accent_driven", "theme_driven", "analogous_driven", "complementary_driven").index(item[0]),
        ),
    )
    return {
        "selected": ranked[0][0],
        "default_for_profile": default_id,
        "ranking": [{"id": sid, **meta} for sid, meta in ranked],
    }


def compile_aesthetic_brief(
    plan: dict,
    *,
    style_text: str = "",
    base_profile_name: str | None = None,
    composition_guidance: dict | None = None,
    subject_guidance: dict | None = None,
    conflict_resolutions: list[str] | None = None,
) -> dict:
    """Compile 9-section ordered aesthetic specification and executable brief from structured decisions."""
    axes = plan["decision_axes"]
    roles = plan["color_roles"]
    typo = plan["accessible_typography"]
    hard = plan["hard_constraints"]
    role_summary = "，".join(
        f"{row['label_zh']} #{row['hex']}({row['area_budget_pct']}%, {row['provenance']})"
        for row in roles
    )
    ref_lines = []
    for rec in plan.get("reference_roles") or []:
        ref_lines.append(
            f"{Path(rec['path']).name} 仅作{rec['label']}（借用 {', '.join(rec['borrow'])}；保留 {', '.join(rec['preserve'])}）"
        )
    if composition_guidance:
        ref_lines.append(composition_guidance["guidance"])
    if subject_guidance:
        ref_lines.append(subject_guidance["guidance"])
    if conflict_resolutions:
        ref_lines.extend(conflict_resolutions)

    must_preserve = [
        "保持已核准的 CAD 路网、地块边界、出入口与乔木圆心坐标零偏移",
        *hard.get("applied_actions", []),
    ]
    sections = [
        {"order": 1, "id": "task_and_medium", "text": f"景观总平彩平表达，表现媒介为 {axes['render_medium']}，参考基底 {base_profile_name or style_text or '默认配置'}。"},
        {"order": 2, "id": "focal_hierarchy", "text": axes["layout_hierarchy"] + "。"},
        {"order": 3, "id": "color_strategy_and_budget", "text": f"采用 {axes['color_strategy_name']}({axes['color_strategy_code']})；首稿 100% 面积预算与色值锚点：{role_summary}。"},
        {"order": 4, "id": "separation_rules", "text": f"主景与底面分离机制：{', '.join(plan.get('separation_mechanisms') or [])}；高饱和色上限 {plan['high_chroma_check']['cap']} 个。"},
        {"order": 5, "id": "typography_and_contrast", "text": f"主文字 #{typo['ink']['hex']}（对比度 {typo['ink']['ratio']}:1），辅助文字 #{typo['muted']['hex']}（{typo['muted']['ratio']}:1），强调标号 #{typo['accent_text']['hex']}（{typo['accent_text']['ratio']}:1），总平线稿 #{typo['linework_hex']}；文字落位对比度不足时优先换字色或加底板卡片。"},
        {"order": 6, "id": "reference_boundaries", "text": "；".join(ref_lines) if ref_lines else "无多图冲突，按单一选定风格与原板 CASE 执行。"},
        {"order": 7, "id": "must_preserve", "text": "；".join(dict.fromkeys(must_preserve)) + "。"},
        {"order": 8, "id": "negative_constraints", "text": "；".join(plan.get("negative_constraints") or []) + "。"},
        {"order": 9, "id": "verification_gates", "text": "；".join(plan.get("review_gates") or []) + "。"},
    ]
    compiled_text = "\n".join(f"{item['order']}. {item['text']}" for item in sections)
    return {
        "sections": sections,
        "compiled_prompt": compiled_text,
    }


def build_aesthetic_plan(
    *,
    style_text: str = "",
    base_profile_id: str | None = None,
    render_medium: str | None = None,
    palette_hex_map: dict[str, str],
    provenance_map: dict[str, str] | None = None,
    requested_strategy: str | None = None,
    secondary_strategy: str | None = None,
    brand_colors: dict[str, str] | None = None,
    forbidden_colors: list[dict] | None = None,
    reference_roles: list[dict] | None = None,
    linework_hex: str = "FFFFFF",
    text_density: str = "normal",
    base_profile_name: str | None = None,
    composition_guidance: dict | None = None,
    subject_guidance: dict | None = None,
    conflict_resolutions: list[str] | None = None,
    config: dict | None = None,
) -> dict:
    cfg = config or load_aesthetic_config()
    strategies = cfg["strategies"]
    brand_colors = dict(brand_colors or {})
    forbidden_colors = list(forbidden_colors or [])
    provenance = {role: (provenance_map or {}).get(role, "recommended_preset") for role in ROLE_LABELS_ZH}

    # Extract canonical role colors from input map.
    roles_hex: dict[str, str] = {}
    defaults = {
        "paper_bg": "F7F7F3",
        "site_base": "C6D1B0",
        "paving": "DDD6C7",
        "planting": "6B8151",
        "water": "9BB7C1",
        "accent": "B77C5B",
    }
    for role, fallback in defaults.items():
        raw = palette_hex_map.get(role) or palette_hex_map.get(role + "_hex") or fallback
        roles_hex[role] = normalize_hex(raw)
    if "warm_paving" in palette_hex_map or "warm_paving_hex" in palette_hex_map:
        roles_hex["warm_paving"] = normalize_hex(palette_hex_map.get("warm_paving") or palette_hex_map["warm_paving_hex"])

    # Step 1: Enforce user hard constraints (brand colors & forbidden colors) before strategy defaults.
    constraint_actions: list[str] = []
    for role, b_hex in brand_colors.items():
        if role == "structure_ink":
            provenance["structure_ink"] = "user_constraint"
            constraint_actions.append(f"锁定用户指定的文字/结构色 {b_hex}")
        else:
            roles_hex[role] = normalize_hex(b_hex)
            provenance[role] = "user_constraint"
            constraint_actions.append(f"锁定用户硬约束 {ROLE_LABELS_ZH.get(role, role)}={roles_hex[role]}")

    forbidden_adjustments: list[dict] = []
    for role in ("paper_bg", "site_base", "paving", "planting", "water", "accent"):
        if role in brand_colors:
            continue
        hit = matches_forbidden(roles_hex[role], forbidden_colors, cfg)
        if hit:
            shifted = shift_away_from_forbidden(roles_hex[role], forbidden_colors, role, cfg)
            forbidden_adjustments.append({
                "role": role,
                "original_hex": roles_hex[role],
                "adjusted_hex": shifted,
                "forbidden_rule": hit["raw"],
            })
            roles_hex[role] = shifted
            provenance[role] = "recommended_preset"
            constraint_actions.append(f"按禁用色约束({hit['raw']})调整 {ROLE_LABELS_ZH[role]} {forbidden_adjustments[-1]['original_hex']} -> {shifted}")

    # Step 2: Select color strategy independently of render medium (3-axis decoupling).
    scoring = score_color_strategies(style_text, base_profile_id, text_density=text_density, config=cfg)
    borrowed_strategy = scoring["selected"]
    has_hard_palette_constraints = bool(brand_colors or forbidden_colors)
    if requested_strategy and requested_strategy != "auto":
        if requested_strategy not in strategies:
            raise ValueError(f"Unknown color strategy {requested_strategy!r}. Valid: {', '.join(sorted(strategies))}")
        primary_strategy = requested_strategy
        strategy_reason = "explicit_user_request"
    elif has_hard_palette_constraints:
        primary_strategy = "custom_constrained"
        strategy_reason = "user_color_hard_constraints"
    else:
        primary_strategy = borrowed_strategy
        strategy_reason = "brief_signal_and_profile_default"

    if secondary_strategy:
        if secondary_strategy not in strategies or secondary_strategy == primary_strategy:
            raise ValueError(f"Invalid secondary strategy {secondary_strategy!r} for primary {primary_strategy!r}")

    strategy_spec = strategies[primary_strategy]
    area_budget = dict(
        strategies[borrowed_strategy]["area_budget_pct"]
        if primary_strategy == "custom_constrained"
        else strategy_spec["area_budget_pct"]
    )
    assert sum(area_budget.values()) == 100, f"Area budget must sum to 100, got {sum(area_budget.values())}"

    # Step 3: Select WCAG-accessible text inks against actual paper background.
    paper_luma = relative_luminance(roles_hex["paper_bg"])
    default_ink = brand_colors.get("structure_ink") or ("E8EDE6" if paper_luma < 0.28 else "293F38")
    default_muted = "B7C8C2" if paper_luma < 0.28 else "52665C"
    ink_choice = select_accessible_ink(
        roles_hex["paper_bg"],
        default_ink,
        min_ratio=float(cfg["contrast_rules"]["body_text_min"]),
        kind="ink",
        config=cfg,
    )
    muted_choice = select_accessible_ink(
        roles_hex["paper_bg"],
        default_muted,
        min_ratio=float(cfg["contrast_rules"]["body_text_min"]),
        kind="muted",
        config=cfg,
    )
    accent_text_choice = ensure_accessible_accent_text(
        roles_hex["accent"],
        roles_hex["paper_bg"],
        min_ratio=3.5,
        forbidden_specs=forbidden_colors,
        config=cfg,
    )
    roles_hex["structure_ink"] = ink_choice["hex"]

    # Step 4: Build normalized 7-role asset table and check high-chroma cap.
    sat_threshold = float(strategy_spec["high_chroma_saturation_threshold"])
    high_chroma_roles = []
    color_role_table = []
    for role in ("paper_bg", "site_base", "paving", "planting", "water", "accent", "structure_ink"):
        hx = roles_hex[role]
        hue, sat, val = hex_to_hsv_deg(hx)
        is_high_chroma = sat >= sat_threshold and role != "structure_ink" and not (val < 0.25 and (sat * val) < 0.16)
        if is_high_chroma:
            high_chroma_roles.append(role)
        color_role_table.append({
            "role": role,
            "label_zh": ROLE_LABELS_ZH[role],
            "hex": hx,
            "area_budget_pct": area_budget[role],
            "provenance": provenance[role],
            "hue_deg": hue,
            "saturation": sat,
            "value": val,
            "luminance": round(relative_luminance(hx), 4),
            "temperature": color_temperature(hx),
            "family": color_family(hx, cfg),
            "high_chroma": is_high_chroma,
        })

    contrast_audit = audit_palette_contrast(
        roles_hex,
        ink_hex=ink_choice["hex"],
        muted_hex=muted_choice["hex"],
        accent_text_hex=accent_text_choice["hex"],
        linework_hex=linework_hex,
        config=cfg,
    )

    # Step 5: Assemble concrete negative constraints & 3-axis summary.
    negative_constraints = list(strategy_spec["failure_modes"])
    for spec in forbidden_colors:
        negative_constraints.append(f"禁止出现用户排除色：{spec['raw']}")
    if len(high_chroma_roles) > int(strategy_spec["high_chroma_role_cap"]):
        negative_constraints.append(
            f"当前高饱和角色({', '.join(high_chroma_roles)})超过策略上限 {strategy_spec['high_chroma_role_cap']} 个，需降低非焦点面饱和度"
        )
    negative_constraints.append("禁止篡改已核准的 CAD 路网、边界、出入口与乔木圆心坐标，禁止虚构未提供的品牌名或标注")

    plan = {
        "version": cfg["version"],
        "decision_axes": {
            "color_strategy": primary_strategy,
            "color_strategy_code": strategy_spec["code"],
            "color_strategy_name": strategy_spec["name"],
            "strategy_reason": strategy_reason,
            "borrowed_area_structure": borrowed_strategy if primary_strategy == "custom_constrained" else primary_strategy,
            "secondary_strategy": secondary_strategy,
            "secondary_scope": (
                f"仅在局部主景节点或水陆交界借用 {strategies[secondary_strategy]['name']}，不改变全图主导面积关系"
                if secondary_strategy
                else None
            ),
            "render_medium": render_medium or "photorealistic_textured",
            "layout_hierarchy": "第一焦点(主广场/主草坪) -> 第二焦点(次级活动场/水岸) -> 辅助信息(图名/图例/比例尺/节点框) -> 退后底图与轻肌理",
        },
        "hard_constraints": {
            "brand_colors": brand_colors,
            "forbidden_colors": [spec["raw"] for spec in forbidden_colors],
            "applied_actions": constraint_actions,
            "forbidden_adjustments": forbidden_adjustments,
        },
        "color_roles": color_role_table,
        "area_budget_total_pct": sum(row["area_budget_pct"] for row in color_role_table),
        "area_budget_note": "首稿设计面积预算（合计 100%），仅作构图起点，与成品实测像素占比分开统计。",
        "high_chroma_check": {
            "roles": high_chroma_roles,
            "count": len(high_chroma_roles),
            "cap": int(strategy_spec["high_chroma_role_cap"]),
            "passed": len(high_chroma_roles) <= int(strategy_spec["high_chroma_role_cap"]),
        },
        "accessible_typography": {
            "ink": ink_choice,
            "muted": muted_choice,
            "accent_text": accent_text_choice,
            "linework_hex": normalize_hex(linework_hex),
        },
        "contrast_audit": contrast_audit,
        "separation_mechanisms": list(strategy_spec["separation_mechanisms"]),
        "reference_roles": reference_roles or [],
        "strategy_scoring": scoring,
        "negative_constraints": list(dict.fromkeys(negative_constraints)),
        "review_gates": [
            "核查用户硬约束（品牌色、禁用色、参考图角色与 CAD 几何）零违背",
            f"核查图名与图例文字在纸面 {roles_hex['paper_bg']} 上的 WCAG 对比度达到 >= 4.5:1",
            "核查主景铺装、核心草坪与水体之间具备清晰明度或冷暖分离，缩略灰度图下阅读顺序明确",
            "核查 100 分审查卡实图回读得分 >= 80 且零硬性否决",
        ],
    }
    plan["design_brief"] = compile_aesthetic_brief(
        plan,
        style_text=style_text,
        base_profile_name=base_profile_name,
        composition_guidance=composition_guidance,
        subject_guidance=subject_guidance,
        conflict_resolutions=conflict_resolutions,
    )
    return plan


def measure_canvas_pixels(image_path: Path) -> dict:
    with Image.open(image_path) as raw:
        width, height = raw.size
        dpi_info = raw.info.get("dpi")
        rgb = raw.convert("RGB")
        scale = min(1.0, 1200.0 / max(width, height))
        if scale < 1.0:
            sampled = rgb.resize((max(1, int(round(width * scale))), max(1, int(round(height * scale)))), Image.Resampling.BILINEAR)
        else:
            sampled = rgb
        arr = np.asarray(sampled, dtype=np.float32) / 255.0
        gray_img = sampled.convert("L")
        edges = np.asarray(gray_img.filter(ImageFilter.FIND_EDGES), dtype=np.float32) / 255.0

    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    maxc = np.maximum(np.maximum(r, g), b)
    minc = np.minimum(np.minimum(r, g), b)
    delta = maxc - minc
    sat = np.where(maxc > 1e-6, delta / np.maximum(maxc, 1e-6), 0.0)
    val = maxc
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b

    hue = np.zeros_like(maxc)
    nonzero = delta > 1e-6
    rm = nonzero & (maxc == r)
    gm = nonzero & (maxc == g) & (~rm)
    bm = nonzero & (~rm) & (~gm)
    hue[rm] = (60.0 * ((g[rm] - b[rm]) / delta[rm])) % 360.0
    hue[gm] = 60.0 * (((b[gm] - r[gm]) / delta[gm]) + 2.0)
    hue[bm] = 60.0 * (((r[bm] - g[bm]) / delta[bm]) + 4.0)

    neutral_light = (sat < 0.12) & (val >= 0.72)
    neutral_dark = (val <= 0.24) & (sat <= 0.50)
    neutral = (sat < 0.10) | neutral_light | neutral_dark
    green_mask = (~neutral) & (hue >= 68.0) & (hue <= 165.0)
    cool_water_mask = (~neutral) & (hue > 165.0) & (hue <= 255.0)
    warm_mask = (~neutral) & ((hue < 68.0) | (hue >= 315.0))
    high_chroma = (sat >= 0.45) & (val >= 0.25)

    p05, p50, p95 = np.percentile(luma, [5, 50, 95])
    return {
        "dimensions_px": [width, height],
        "aspect_ratio": round(width / max(1, height), 4),
        "dpi": [round(float(dpi_info[0]), 2), round(float(dpi_info[1]), 2)] if isinstance(dpi_info, tuple) and len(dpi_info) >= 2 else None,
        "measured_canvas_shares_pct": {
            "neutral_light": round(float(np.mean(neutral_light) * 100.0), 2),
            "neutral_dark": round(float(np.mean(neutral_dark) * 100.0), 2),
            "botanical_green": round(float(np.mean(green_mask) * 100.0), 2),
            "warm_earth_paving": round(float(np.mean(warm_mask) * 100.0), 2),
            "cool_water_blue": round(float(np.mean(cool_water_mask) * 100.0), 2),
            "high_chroma_pixels": round(float(np.mean(high_chroma) * 100.0), 2),
        },
        "luminance_percentiles": {
            "p05": round(float(p05), 4),
            "p50": round(float(p50), 4),
            "p95": round(float(p95), 4),
            "dynamic_range": round(float(p95 - p05), 4),
        },
        "mean_saturation": round(float(np.mean(sat)), 4),
        "edge_density": round(float(np.mean(edges > 0.14)), 4),
    }


def _extract_board_palette(job: dict | None, registration: dict | None, brief: dict | None = None) -> tuple[dict[str, str], str, str, str, dict | None]:
    applied = (registration or {}).get("applied_style_recipe") or {}
    aesthetic = applied.get("aesthetic_system") if isinstance(applied, dict) else None
    presentation = (brief or {}).get("presentation") or {}
    pres_palette = presentation.get("palette") or {}

    palette_map: dict[str, str] = {}
    # 1. Ground truth from actual rendered print-job layers first (mode per group avoids backdrop outlier bias).
    rendered_groups = _collect_rendered_group_colors(job, registration)
    for role in ("paper_bg", "site_base", "paving", "planting", "water", "accent"):
        cols = rendered_groups.get(role)
        if cols:
            palette_map[role] = Counter(cols).most_common(1)[0][0]

    # 1b. Fill from registration.presentation.paint_summary if recorded on default non-recipe runs.
    paint_summary = ((registration or {}).get("presentation") or {}).get("paint_summary") or {}
    for role, val in (paint_summary.get("base_palette") or {}).items():
        if val:
            palette_map.setdefault(role, normalize_hex(val))

    # 2. Fill remaining roles from applied_style_recipe (aesthetic_system / palette_overrides / target_palette).
    if aesthetic and aesthetic.get("color_roles"):
        for row in aesthetic["color_roles"]:
            palette_map.setdefault(row["role"], normalize_hex(row["hex"]))
    overrides = applied.get("palette_overrides") or {}
    for ov_key, role in (("solid", "paper_bg"), ("sites", "site_base"), ("planting", "planting")):
        if overrides.get(ov_key):
            palette_map.setdefault(role, normalize_hex(overrides[ov_key]))
    tp = applied.get("target_palette") or {}
    for role, key in PALETTE_ROLE_TO_RECIPE_KEY.items():
        entry = tp.get(key)
        raw = entry.get("active_hex") if isinstance(entry, dict) else entry
        if raw:
            palette_map.setdefault(role, normalize_hex(raw))

    # 3. Fall back to brief presentation palette only for roles absent in rendered job and recipe.
    for role, key in PALETTE_ROLE_TO_RECIPE_KEY.items():
        if pres_palette.get(key):
            palette_map.setdefault(role, normalize_hex(pres_palette[key]))

    palette_map.setdefault("paper_bg", "F9F9F5")
    palette_map.setdefault("site_base", "91A870")
    palette_map.setdefault("paving", "BFC3BE")
    palette_map.setdefault("planting", "526C40")
    palette_map.setdefault("water", "819FAB")

    # Recover actual ink, muted, and linework colors from job texts / linework_proof when present.
    ink_hex = None
    muted_hex = None
    accent_from_text = None
    if job and job.get("texts"):
        paper_ref = palette_map["paper_bg"]
        text_items = [item for item in job["texts"] if item.get("color")]
        if text_items:
            # Main ink is the color used by the largest display/body labels (highest font pt or highest contrast on paper).
            sized = sorted(
                text_items,
                key=lambda it: (float(it.get("pt") or it.get("size") or 0.0), contrast_ratio(normalize_hex(it["color"]), paper_ref)),
                reverse=True,
            )
            ink_hex = normalize_hex(sized[0]["color"])
            distinct = []
            for item in text_items:
                col = normalize_hex(item["color"])
                if col != ink_hex and col not in distinct:
                    distinct.append(col)
            low_sat = [c for c in distinct if hex_to_hsv_deg(c)[1] < 0.25]
            high_sat = [c for c in distinct if hex_to_hsv_deg(c)[1] >= 0.25]
            if low_sat:
                muted_hex = max(low_sat, key=lambda c: contrast_ratio(c, paper_ref))
            elif distinct:
                muted_hex = distinct[0]
            if high_sat:
                accent_from_text = high_sat[0]

    if accent_from_text and "accent" not in palette_map:
        palette_map["accent"] = accent_from_text
    palette_map.setdefault("accent", "A67D64")
    if aesthetic and aesthetic.get("accessible_typography"):
        ink_hex = ink_hex or aesthetic["accessible_typography"]["ink"]["hex"]
        muted_hex = muted_hex or aesthetic["accessible_typography"]["muted"]["hex"]
    paper_luma = relative_luminance(palette_map.get("paper_bg", "F9F9F5"))
    ink_hex = ink_hex or ("E8EDE6" if paper_luma < 0.28 else "293F38")
    muted_hex = muted_hex or ("B7C8C2" if paper_luma < 0.28 else "52665C")
    linework_hex = normalize_hex(
        ((job or {}).get("linework_proof") or {}).get("color")
        or presentation.get("linework_color")
        or "FFFFFF"
    )
    return palette_map, ink_hex, muted_hex, linework_hex, aesthetic


def _collect_rendered_group_colors(job: dict | None, registration: dict | None) -> dict[str, list[str]]:
    """Collect all distinct rendered hex colors per CAD role from print-job layers."""
    collected: dict[str, list[str]] = {}
    if not job:
        return collected
    layers_by_name = {g["name"]: g.get("children", []) for g in job.get("layers", [])}
    group_names = (registration or {}).get("group_names") or {}
    for role, gkey in (
        ("paper_bg", "paper"),
        ("site_base", "fields"),
        ("paving", "paving"),
        ("planting", "planting"),
        ("water", "water_context"),
    ):
        gname = group_names.get(gkey)
        cols = [normalize_hex(item["color"]) for item in layers_by_name.get(gname, []) if item.get("color")]
        if cols:
            collected[role] = cols
    layout_group = group_names.get("layout")
    for item in layers_by_name.get(layout_group, []):
        if item.get("name") == "页眉短线" and item.get("color"):
            collected["accent"] = [normalize_hex(item["color"])]
            break
    text_cols = [normalize_hex(item["color"]) for item in (job.get("texts") or []) if item.get("color")]
    if text_cols:
        collected["structure_ink"] = text_cols
    return collected


def audit_text_pixel_contrast(
    preview_path: Path,
    job: dict,
    *,
    text_bboxes: dict[str, tuple[int, int, int, int]] | None = None,
    config: dict | None = None,
) -> dict:
    """Sample actual rendered PNG background pixels behind each text label and compute real WCAG contrast."""
    cfg = config or load_aesthetic_config()
    rules = cfg["contrast_rules"]
    body_min = float(rules["body_text_min"])
    title_min = float(rules["display_title_min"])
    texts = [item for item in (job.get("texts") or []) if item.get("color") and "x" in item and "y" in item]
    if not texts:
        return {
            "checked_count": 0,
            "min_ratio": None,
            "passed": True,
            "failing_primary_labels": [],
            "failing_labels": [],
            "warning_labels": [],
            "samples": [],
        }

    dpi = float(job.get("dpi") or 300.0)
    samples = []
    failing_primary = []
    failing_labels = []
    warning_labels = []

    with Image.open(preview_path) as raw:
        rgb = raw.convert("RGB")
        w, h = rgb.size
        for item in texts:
            label_name = str(item.get("name") or item.get("text") or "")
            text_val = str(item.get("text") or "")
            fg_hex = normalize_hex(item["color"])
            fg_arr = np.asarray(hex_to_rgb(fg_hex), dtype=np.float32)
            pt = float(item.get("pt") or item.get("size") or 8.0)
            px_h = max(12, int(round(pt * dpi / 72.0)))
            is_badge = label_name.startswith("图中索引")

            if text_bboxes and label_name in text_bboxes:
                l, t, r, b = text_bboxes[label_name]
                pad = 4 if is_badge else max(4, min(14, int(round((b - t) * 0.28))))
                x0, y0 = max(0, int(l) - pad), max(0, int(t) - pad)
                x1, y1 = min(w, int(r) + pad), min(h, int(b) + pad)
            else:
                tx, ty = int(round(float(item["x"]))), int(round(float(item["y"])))
                if is_badge:
                    # Stay strictly inside the circular marker disc (radius ~20px).
                    x0, y0 = max(0, tx - 14), max(0, ty - 22)
                    x1, y1 = min(w, tx + 14), min(h, ty + 6)
                else:
                    est_w = max(px_h, int(round(len(text_val) * px_h * 0.65)))
                    align = str(item.get("align") or "left").lower()
                    if align == "center":
                        x0, x1 = max(0, tx - est_w // 2 - 6), min(w, tx + est_w // 2 + 6)
                    elif align == "right":
                        x0, x1 = max(0, tx - est_w - 6), min(w, tx + 6)
                    else:
                        x0, x1 = max(0, tx - 6), min(w, tx + est_w + 6)
                    y0 = max(0, ty - int(round(px_h * 1.10)))
                    y1 = min(h, ty + int(round(px_h * 0.25)))

            if x1 <= x0 or y1 <= y0:
                continue
            crop = np.asarray(rgb.crop((x0, y0, x1, y1)), dtype=np.float32).reshape(-1, 3)
            dist = np.linalg.norm(crop - fg_arr[None, :], axis=1)
            bg_pixels = crop[dist > 36.0]
            if len(bg_pixels) < 8:
                bg_pixels = crop
            med_rgb = tuple(float(v) for v in np.median(bg_pixels, axis=0))
            bg_hex = rgb_to_hex(med_rgb)
            ratio = contrast_ratio(fg_hex, bg_hex)

            is_display = pt >= 14.0 or (len(text_val.strip()) <= 2 and pt >= 10.0)
            threshold = title_min if is_display else body_min
            is_primary = (
                pt >= 10.5
                or label_name.startswith("图例文字")
                or label_name in ("图例", "制图比例")
                or label_name.startswith("节点名称")
            )
            if ratio >= threshold:
                status = "pass"
            elif ratio >= title_min:
                status = "warn"
            else:
                status = "fail"

            row = {
                "name": label_name,
                "pt": pt,
                "fg": fg_hex,
                "measured_bg": bg_hex,
                "ratio": ratio,
                "threshold": threshold,
                "primary": is_primary,
                "status": status,
                "box": [x0, y0, x1, y1],
            }
            samples.append(row)
            if status == "fail":
                failing_labels.append(row)
                if is_primary:
                    failing_primary.append(row)
            elif status == "warn":
                warning_labels.append(row)

    min_ratio = min((s["ratio"] for s in samples), default=None)
    return {
        "checked_count": len(samples),
        "min_ratio": min_ratio,
        "passed": len(failing_primary) == 0,
        "failing_primary_labels": failing_primary,
        "failing_labels": failing_labels,
        "warning_labels": warning_labels,
        "samples": samples,
    }


def audit_board_aesthetics(
    *,
    preview_path: Path | None,
    job: dict | None = None,
    registration: dict | None = None,
    verify_report: dict | None = None,
    brief: dict | None = None,
    expected_size: tuple[int, int] | None = None,
    text_bboxes: dict[str, tuple[int, int, int, int]] | None = None,
    config: dict | None = None,
) -> dict:
    cfg = config or load_aesthetic_config()
    rubric = cfg["review_rubric"]
    hard_fails: list[str] = []
    actions: list[tuple[int, str]] = []

    palette_map, ink_hex, muted_hex, linework_hex, existing_aesthetic = _extract_board_palette(job, registration, brief)
    rendered_groups = _collect_rendered_group_colors(job, registration)
    paint_summary = ((registration or {}).get("presentation") or {}).get("paint_summary") or {}
    accent_text_hex = paint_summary.get("accent_text")
    if not accent_text_hex and job and job.get("texts"):
        for item in job["texts"]:
            txt = str(item.get("text") or "").strip()
            nm = str(item.get("name") or "")
            pt = float(item.get("pt") or item.get("size") or 0.0)
            if len(txt) == 1 and pt >= 10.0 and not nm.startswith("图中索引") and item.get("color"):
                accent_text_hex = normalize_hex(item["color"])
                break
    if not accent_text_hex and existing_aesthetic:
        accent_text_hex = ((existing_aesthetic.get("accessible_typography") or {}).get("accent_text") or {}).get("hex")
    strategy_id = (
        (existing_aesthetic or {}).get("decision_axes", {}).get("color_strategy")
        or cfg["profile_default_strategy"].get(
            ((registration or {}).get("library") or {}).get("profile") or "",
            "theme_driven",
        )
    )
    strategy_spec = cfg["strategies"].get(strategy_id, cfg["strategies"]["theme_driven"])
    contrast = audit_palette_contrast(
        palette_map,
        ink_hex=ink_hex,
        muted_hex=muted_hex,
        accent_text_hex=accent_text_hex,
        linework_hex=linework_hex,
        config=cfg,
    )

    # 1. Visual readback check (honesty hard gate).
    visual_metrics = None
    measured_text = None
    if preview_path is None or not Path(preview_path).is_file():
        hard_fails.append("未找到可核读的实际导出成品图像，不能宣称视觉验收通过")
        actions.append((0, "导出并读取实际成品 PNG 后再执行视觉美学审查"))
    else:
        visual_metrics = measure_canvas_pixels(Path(preview_path))
        if job and job.get("texts"):
            measured_text = audit_text_pixel_contrast(Path(preview_path), job, text_bboxes=text_bboxes, config=cfg)
            contrast["measured_text_contrast"] = measured_text

    # 2. Hard-constraint & geometry gates.
    if expected_size and visual_metrics:
        ew, eh = expected_size
        aw, ah = visual_metrics["dimensions_px"]
        if abs(aw - ew) > 2 or abs(ah - eh) > 2:
            hard_fails.append(f"成品像素尺寸 {aw}x{ah} 偏离目标幅面 {ew}x{eh}")
            actions.append((0, f"按目标幅面与 DPI 重新导出精确 {ew}x{eh} 像素成图"))

    hard_constraints = (existing_aesthetic or {}).get("hard_constraints") or {}
    for role, expected_hex in (hard_constraints.get("brand_colors") or {}).items():
        if role == "structure_ink":
            continue
        expected_norm = normalize_hex(expected_hex)
        rendered_set = set(rendered_groups.get(role) or [])
        actual_hex = palette_map.get(role)
        if expected_norm not in rendered_set and actual_hex and normalize_hex(actual_hex) != expected_norm:
            hard_fails.append(f"品牌硬约束 {role}={expected_norm} 在最终色板中被偏移为 {actual_hex}")
            actions.append((0, f"恢复 {role} 为用户锁定色值 {expected_norm}"))

    forbidden_specs = parse_forbidden_colors(hard_constraints.get("forbidden_colors") or [], cfg)
    if forbidden_specs:
        locked_brand = set((hard_constraints.get("brand_colors") or {}).keys())
        for role in ("paper_bg", "site_base", "paving", "planting", "water", "accent"):
            if role in locked_brand:
                continue
            candidates = []
            if role in palette_map:
                candidates.append(palette_map[role])
            for rendered_hex in rendered_groups.get(role) or []:
                if rendered_hex not in candidates:
                    candidates.append(rendered_hex)
            for cand_hex in candidates:
                hit = matches_forbidden(cand_hex, forbidden_specs, cfg)
                if hit:
                    hard_fails.append(f"最终色板 {role}={cand_hex} 违反用户禁用色约束({hit['raw']})")
                    actions.append((0, f"将 {role}({cand_hex}) 偏移出禁用色范围 {hit['raw']}"))
                    break

    for fail_msg in contrast["hard_failures"]:
        hard_fails.append(fail_msg)
        actions.append((3 if "WCAG" in fail_msg else 1, fail_msg))

    if measured_text and measured_text["failing_primary_labels"]:
        worst = min(measured_text["failing_primary_labels"], key=lambda r: r["ratio"])
        msg = (
            f"实图文字 '{worst['name']}'({worst['fg']}) 在实测底色 #{worst['measured_bg']} 上"
            f" WCAG 对比度仅 {worst['ratio']}:1，低于 {worst['threshold']}:1 最低可读线"
        )
        hard_fails.append(msg)
        actions.append((3, f"调整 '{worst['name']}' 字色或增加纸面底板，使实测对比度 >= {worst['threshold']}:1"))

    if verify_report:
        eff_cov = verify_report.get("effective_fill_coverage_ratio")
        if isinstance(eff_cov, (int, float)) and eff_cov < 0.90:
            hard_fails.append(f"CAD 有效填充覆盖率仅 {eff_cov:.3f}，存在大面积漏填底面")
            actions.append((0, "补齐未填充 CAD 区域后再进行视觉验收"))

    # 3. 100-point rubric scoring across 6 dimensions.
    # Dimension 1: Color strategy & roles (25)
    s_color = 25
    color_notes = []
    sat_th = float(strategy_spec["high_chroma_saturation_threshold"])
    high_chroma_roles = [
        r for r in ("paper_bg", "site_base", "paving", "planting", "water", "accent")
        if r in palette_map
        and (lambda hsv: hsv[1] >= sat_th and not (hsv[2] < 0.25 and (hsv[1] * hsv[2]) < 0.16))(hex_to_hsv_deg(palette_map[r]))
    ]
    if len(high_chroma_roles) > int(strategy_spec["high_chroma_role_cap"]):
        s_color -= 6
        color_notes.append(f"高饱和色角色数({len(high_chroma_roles)})超过策略上限({strategy_spec['high_chroma_role_cap']})")
        actions.append((2, f"降低非焦点面({', '.join(high_chroma_roles)})饱和度，将高饱和角色控制在 {strategy_spec['high_chroma_role_cap']} 个以内"))
    if visual_metrics:
        hc_pct = visual_metrics["measured_canvas_shares_pct"]["high_chroma_pixels"]
        if hc_pct > float(strategy_spec["accent_max_pct"]) + 10.0:
            s_color -= 6
            color_notes.append(f"实测高饱和像素占比 {hc_pct}% 偏高（策略点缀上限 {strategy_spec['accent_max_pct']}%）")
            actions.append((2, f"收敛全图高饱和色面积至 {strategy_spec['accent_max_pct']}% 附近，保留主次对比"))
        elif hc_pct > float(strategy_spec["accent_max_pct"]) + 3.0:
            s_color -= 2
            color_notes.append(f"实测高饱和像素占比 {hc_pct}% 略高于首稿点缀上限 {strategy_spec['accent_max_pct']}%")
    if not color_notes:
        color_notes.append(f"遵循 {strategy_spec['name']}({strategy_spec['code']})，色彩角色与高饱和占比受控")

    # Dimension 2: Layout & hierarchy (20)
    s_layout = 20
    layout_notes = []
    if visual_metrics:
        dyn = visual_metrics["luminance_percentiles"]["dynamic_range"]
        neutral_quiet = visual_metrics["measured_canvas_shares_pct"]["neutral_light"] + visual_metrics["measured_canvas_shares_pct"]["neutral_dark"]
        if dyn < 0.25:
            s_layout -= 6
            layout_notes.append(f"整图亮度动态范围仅 {dyn:.2f}，主次景明暗层级偏平")
            actions.append((1, "强化主景广场与周边安静区的明度阶梯，拉大缩略灰度图动态范围至 >= 0.30"))
        if neutral_quiet < 10.0:
            s_layout -= 4
            layout_notes.append(f"中性留白/安静缓冲面占比仅 {neutral_quiet:.1f}%，图面偏满")
            actions.append((1, "扩大图幅边白与周边退后底面，保留至少 15% 安静缓冲区域"))
        if visual_metrics["edge_density"] > 0.34:
            s_layout -= 3
            layout_notes.append(f"边缘密度 {visual_metrics['edge_density']:.2f} 偏密，弱化次要肌理与参照线")
            actions.append((4, "降低测绘参照或次要草坪肌理不透明度以减少局部视觉噪点"))
    if not layout_notes:
        layout_notes.append("主次景明暗阶梯与安静留白比例清晰")

    # Dimension 3: Contrast & readability (20)
    s_contrast = 20
    contrast_notes = []
    if contrast["pairs"]["body_on_paper"]["status"] == "fail":
        s_contrast -= 10
        contrast_notes.append(f"正文对比度 {contrast['pairs']['body_on_paper']['ratio']}:1 不达标")
    if contrast["pairs"]["muted_on_paper"]["status"] == "fail":
        s_contrast -= 4
        contrast_notes.append(f"辅助文字对比度 {contrast['pairs']['muted_on_paper']['ratio']}:1 偏低")
        actions.append((3, "调整辅助注记与比例尺刻度文字色使对比度 >= 4.5:1"))
    elif contrast["pairs"]["muted_on_paper"]["status"] == "warn":
        s_contrast -= 2
        contrast_notes.append(f"辅助文字对比度 {contrast['pairs']['muted_on_paper']['ratio']}:1 略低于 4.5:1")
    if contrast["separation"]["paving_vs_site"]["status"] == "fail":
        s_contrast -= 6
        contrast_notes.append("主景铺装与草地基调缺少清晰分离")
    elif contrast["separation"]["paving_vs_site"]["status"] == "warn":
        s_contrast -= 3
        contrast_notes.append("主景铺装与草地基调分离度偏温和，建议适度拉大主广场与草地明度差")
        actions.append((1, "适度提亮主广场铺装或压暗相邻草坪，提高缩略灰度图下的主景分离度"))
    elif contrast["separation"]["paving_vs_site"]["delta_luminance"] < float(cfg["contrast_rules"]["subject_ground_preferred_delta_luma"]) and not contrast["separation"]["paving_vs_site"]["temperature_split"] and contrast["separation"]["paving_vs_site"]["hue_gap_deg"] < 35.0:
        s_contrast -= 2
        contrast_notes.append("主景铺装与草地亮度差接近下限，建议适度提亮铺装或压暗邻近林缘")
    if measured_text and measured_text["checked_count"] > 0:
        aux_fails = [r for r in measured_text["failing_labels"] if not r["primary"]]
        if measured_text["failing_primary_labels"]:
            s_contrast -= 8
            names = "、".join(r["name"] for r in measured_text["failing_primary_labels"][:3])
            contrast_notes.append(f"实图关键文字({names})底色对比度不足")
        if aux_fails:
            s_contrast -= min(6, 2 * len(aux_fails))
            worst_aux = min(aux_fails, key=lambda r: r["ratio"])
            names = "、".join(r["name"] for r in aux_fails[:4])
            contrast_notes.append(f"实图辅助标注({names})落在深/彩底面上，最低对比度仅 {worst_aux['ratio']}:1")
            actions.append((
                3,
                f"为辅助标注({names})增加干净纸面底板或调整字色，消除实测底色 #{worst_aux['measured_bg']} 低对比({worst_aux['ratio']}:1)",
            ))
        elif measured_text["warning_labels"]:
            s_contrast -= 1
            names = "、".join(r["name"] for r in measured_text["warning_labels"][:3])
            contrast_notes.append(f"实图部分次要文字({names})实测对比度略低于 4.5:1")
    if not contrast_notes:
        contrast_notes.append(
            f"图名正文对比度 {contrast['pairs']['body_on_paper']['ratio']}:1，辅助标注 {contrast['pairs']['muted_on_paper']['ratio']}:1，主景分离明确"
        )

    # Dimension 4: Landscape semantics (15)
    s_semantics = 15
    sem_notes = []
    if verify_report:
        if verify_report.get("trees_outside_explicit_fill", 0) > 0:
            s_semantics -= 4
            sem_notes.append(f"存在 {verify_report['trees_outside_explicit_fill']} 株树位于显式填充面外")
        if verify_report.get("lawn_overlay") and verify_report["lawn_overlay"].get("outside_grass_pixels", 0) > 0:
            s_semantics -= 4
            sem_notes.append("草坪肌理存在越出草地边界像素")
            actions.append((4, "按 CAD 草地蒙版重新裁切草坪肌理，确保铺装与树池越界像素归零"))
    if not sem_notes:
        sem_notes.append("地类、草坪、铺装与植物位置语义一致")

    # Dimension 5: Style & craft consistency (10)
    s_craft = 10
    craft_notes = []
    if verify_report and verify_report.get("asset_case"):
        craft_notes.append(f"统一绑定原板套系 {verify_report['asset_case'].get('id')}，树冠风格一致")
    elif verify_report and verify_report.get("photoshop_light_toggle"):
        craft_notes.append("已完成 Photoshop 原生光影开关差值回读")
    else:
        craft_notes.append("表现媒介与色阶规则统一")

    # Dimension 6: Engineering & delivery (10)
    s_eng = 10
    eng_notes = []
    if visual_metrics is None:
        s_eng -= 6
        eng_notes.append("缺少实际像素回读")
    if verify_report:
        if verify_report.get("unfilled_zones_over_threshold"):
            s_eng -= 3
            eng_notes.append(f"存在 {verify_report['unfilled_zones_over_threshold']} 处超阈值未填区")
        detail_err = (verify_report.get("site_detail_readback") or {}).get(
            "max_detail_boundary_px",
            verify_report.get("max_detail_boundary_px"),
        )
        if detail_err is not None and detail_err > 2.5:
            s_eng -= 2
            eng_notes.append("细节边界对齐误差偏大")
    if not eng_notes:
        eng_notes.append("像素幅面、CAD 对位与可编辑分层回读完整")

    breakdown = [
        {"id": "color_strategy_and_roles", "name": "配色策略与角色分工", "score": max(0, s_color), "max_score": 25, "notes": color_notes},
        {"id": "layout_and_hierarchy", "name": "构图层级与留白秩序", "score": max(0, s_layout), "max_score": 20, "notes": layout_notes},
        {"id": "contrast_and_readability", "name": "对比分离与文字可读性", "score": max(0, s_contrast), "max_score": 20, "notes": contrast_notes},
        {"id": "landscape_semantics", "name": "景观语义与场景识别度", "score": max(0, s_semantics), "max_score": 15, "notes": sem_notes},
        {"id": "style_and_craft_consistency", "name": "风格质感与视觉一致性", "score": max(0, s_craft), "max_score": 10, "notes": craft_notes},
        {"id": "engineering_and_delivery", "name": "工程合规与商业交付", "score": max(0, s_eng), "max_score": 10, "notes": eng_notes},
    ]
    total_score = sum(item["score"] for item in breakdown)
    threshold = int(rubric["pass_threshold"])
    actions.sort(key=lambda item: item[0])
    top_actions = list(dict.fromkeys(msg for _, msg in actions))[:3]

    return {
        "visual_review_completed": visual_metrics is not None,
        "strategy_id": strategy_id,
        "strategy_name": strategy_spec["name"],
        "pass_threshold": threshold,
        "total_score": total_score,
        "hard_fails": hard_fails,
        "passed": (not hard_fails) and (total_score >= threshold),
        "rubric_breakdown": breakdown,
        "contrast_audit": contrast,
        "measured_visual_metrics": visual_metrics,
        "iteration_actions": top_actions,
        "iteration_priority_order": rubric["iteration_priority"],
    }


def main() -> None:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_contrast = sub.add_parser("contrast", help="Compute WCAG 2.1 contrast ratio between foreground and background hex colors")
    p_contrast.add_argument("fg", help="Foreground hex color")
    p_contrast.add_argument("bg", help="Background hex color")

    p_audit = sub.add_parser("audit", help="Run 100-point real-image aesthetic audit on a board work directory or image")
    p_audit.add_argument("target", type=Path, help="Work directory containing print-job.json/registration.json or direct PNG path")
    p_audit.add_argument("--brief", type=Path, default=None, help="Optional project brief JSON")
    p_audit.add_argument("--output", type=Path, default=None, help="Optional JSON file to write report")

    args = parser.parse_args()
    if args.command == "contrast":
        fg = normalize_hex(args.fg)
        bg = normalize_hex(args.bg)
        ratio = contrast_ratio(fg, bg)
        result = {
            "fg": fg,
            "bg": bg,
            "contrast_ratio": ratio,
            "aa_body_pass": ratio >= 4.5,
            "aa_display_pass": ratio >= 3.0,
            "recommended_ink": select_accessible_ink(bg, fg, min_ratio=4.5),
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.command == "audit":
        target: Path = args.target
        job = registration = verify_report = brief_data = None
        expected_size = None
        preview_path = None
        if target.is_dir():
            job_path = target / "print-job.json"
            reg_path = target / "registration.json"
            aud_path = target / "audit.json"
            if job_path.is_file():
                job = json.loads(job_path.read_text(encoding="utf-8-sig"))
                if job.get("preview"):
                    preview_path = Path(job["preview"])
                if job.get("size"):
                    expected_size = (int(job["size"][0]), int(job["size"][1]))
            if reg_path.is_file():
                registration = json.loads(reg_path.read_text(encoding="utf-8-sig"))
            if aud_path.is_file():
                verify_report = json.loads(aud_path.read_text(encoding="utf-8-sig"))
        elif target.is_file():
            preview_path = target
        else:
            parser.error(f"Target not found: {target}")
        if args.brief and args.brief.is_file():
            brief_data = json.loads(args.brief.read_text(encoding="utf-8-sig"))
        report = audit_board_aesthetics(
            preview_path=preview_path,
            job=job,
            registration=registration,
            verify_report=verify_report,
            brief=brief_data,
            expected_size=expected_size,
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

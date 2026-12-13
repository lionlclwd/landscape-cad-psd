"""Validate project-owned style presets and apply their rendering overrides."""

import json
import re
from pathlib import Path

from aesthetic_system import PALETTE_ROLE_TO_RECIPE_KEY, normalize_hex

KIND = "landscape-style-preset"
PROFILES = Path(__file__).resolve().parents[1] / "references" / "style-profiles.json"


def _number(value, field, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"{field} must be a number from {low} to {high}")
    return value


def _object(value, fields, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    if unknown := value.keys() - fields:
        raise ValueError(f"Unknown {label} fields: {', '.join(sorted(unknown))}")
    return value


def validate_custom_preset(value):
    fields = {"kind", "version", "id", "name", "base_style", "palette", "shadow", "linework_scale"}
    value = _object(value, fields, "preset")
    if value.get("kind") != KIND or type(value.get("version")) is not int or value["version"] != 1:
        raise ValueError(f"Expected kind={KIND} and version=1")
    preset_id, name, base_style = (value.get(key) for key in ("id", "name", "base_style"))
    if not isinstance(preset_id, str) or len(preset_id) > 64 or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", preset_id):
        raise ValueError("id must start with a lowercase letter and use lowercase letters, numbers and single hyphens")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be a nonempty string")
    builtins = {row["id"] for row in json.loads(PROFILES.read_text("utf-8"))["profiles"]}
    if not isinstance(base_style, str) or base_style not in builtins:
        raise ValueError("base_style must be a built-in preset ID from styles")
    if preset_id in builtins:
        raise ValueError("id must differ from all built-in preset IDs")
    palette = _object(value.get("palette", {}), PALETTE_ROLE_TO_RECIPE_KEY.keys(), "palette")
    shadow = _object(value.get("shadow", {}), {"opacity", "blur_px"}, "shadow")
    normalized = dict(value, name=name.strip(), palette={role: normalize_hex(color) for role, color in palette.items()})
    normalized["shadow"] = {}
    if "opacity" in shadow:
        normalized["shadow"]["opacity"] = _number(shadow["opacity"], "shadow.opacity", 0, 1)
    if "blur_px" in shadow:
        normalized["shadow"]["blur_px"] = _number(shadow["blur_px"], "shadow.blur_px", 0, 40)
    if "linework_scale" in value:
        normalized["linework_scale"] = _number(value["linework_scale"], "linework_scale", .4, 2.5)
    return normalized


def apply_custom_overrides(recipe, preset):
    for role, color in preset["palette"].items():
        recipe["target_palette"][PALETTE_ROLE_TO_RECIPE_KEY[role]] = dict(
            active_hex=color, source="user_constraint",
        )
    shadow = recipe["shadow_preset"]
    if "opacity" in preset["shadow"]:
        opacity = preset["shadow"]["opacity"]
        shadow.update(shadow_opacity=opacity, cast_alpha=round(opacity * 255), contact_alpha=round(opacity * 155))
    if "blur_px" in preset["shadow"]:
        blur = preset["shadow"]["blur_px"]
        shadow.update(cast_blur_px=blur, contact_blur_px=round(blur * 1.25, 2))

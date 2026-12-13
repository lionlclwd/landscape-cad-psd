"""Landscape planting budget estimation, quantity reconciliation, and BOQ reporting."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parents[1]
DEFAULT_CATALOG_PATH = SKILL_ROOT / "references" / "cost-catalog.json"

GRADE_ORDER = ("economy", "standard", "boutique", "flagship")
SEASONS = ("spring", "summer", "autumn", "winter")
SEASON_LABELS = {"spring": "春", "summer": "夏", "autumn": "秋", "winter": "冬"}
TREE_CATEGORIES = ("specimen_tree", "backbone_tree", "accent_small_tree")
WOODY_CATEGORIES = ("specimen_tree", "backbone_tree", "accent_small_tree", "shrub_ball")
GROUND_CATEGORIES = ("lawn", "groundcover", "shrub_mass", "flower_border")

_CATALOG_CACHE: dict[str, dict[str, Any]] = {}


def load_cost_catalog(catalog_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(catalog_path).resolve() if catalog_path else DEFAULT_CATALOG_PATH.resolve()
    key = str(path)
    if key not in _CATALOG_CACHE:
        _CATALOG_CACHE[key] = json.loads(path.read_text(encoding="utf-8-sig"))
    return _CATALOG_CACHE[key]


def _round2(value: float) -> float:
    return round(float(value) + 1e-12, 2)


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(float(value)) else default
    text = str(value).strip().replace(",", "").replace("，", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else default


def _apportion_int(total: int, weights: list[float]) -> list[int]:
    """Largest-remainder integer apportionment preserving exact sum."""
    if total <= 0 or not weights:
        return [0] * len(weights)
    cleaned = [max(0.0, float(weight)) for weight in weights]
    total_weight = sum(cleaned)
    if total_weight <= 0:
        cleaned = [1.0] * len(weights)
        total_weight = float(len(weights))
    exact = [total * weight / total_weight for weight in cleaned]
    floors = [int(math.floor(val)) for val in exact]
    remainder = total - sum(floors)
    order = sorted(range(len(exact)), key=lambda idx: (exact[idx] - floors[idx], cleaned[idx], -idx), reverse=True)
    for idx in order[:remainder]:
        floors[idx] += 1
    return floors


def _reconcile_rounded(values: list[float], target_total: float, digits: int = 2) -> list[float]:
    """Round a list of floats so their sum matches round(target_total, digits) exactly."""
    if not values:
        return []
    scale = 10 ** digits
    target_units = int(round(target_total * scale))
    exact_units = [val * scale for val in values]
    floors = [int(math.floor(val + 1e-9)) for val in exact_units]
    diff = target_units - sum(floors)
    if diff > 0:
        order = sorted(range(len(values)), key=lambda idx: (exact_units[idx] - floors[idx], -idx), reverse=True)
        for idx in order[:diff]:
            floors[idx] += 1
    elif diff < 0:
        order = sorted(range(len(values)), key=lambda idx: (exact_units[idx] - floors[idx], idx))
        for idx in order[: (-diff)]:
            if floors[idx] > 0:
                floors[idx] -= 1
    return [round(unit_val / scale, digits) for unit_val in floors]


def normalize_species_name(raw_name: str, catalog: dict[str, Any]) -> tuple[str, bool]:
    """Resolve aliases and trailing A/B grade tags into a canonical catalog species name."""
    cleaned = str(raw_name or "").strip()
    if not cleaned:
        return "", False
    species_db = catalog["species_catalog"]
    aliases = catalog.get("species_aliases") or {}
    if cleaned in species_db:
        return cleaned, True
    if cleaned in aliases and aliases[cleaned] in species_db:
        return aliases[cleaned], True
    stripped_ab = re.sub(r"[A-Za-z0-9]+$", "", cleaned).strip()
    if stripped_ab in species_db:
        return stripped_ab, True
    if stripped_ab in aliases and aliases[stripped_ab] in species_db:
        return aliases[stripped_ab], True
    stripped_paren = re.sub(r"[（(].*?[）)]", "", stripped_ab).strip()
    if stripped_paren in species_db:
        return stripped_paren, True
    if stripped_paren in aliases and aliases[stripped_paren] in species_db:
        return aliases[stripped_paren], True
    for candidate in sorted(species_db.keys(), key=len, reverse=True):
        if len(candidate) >= 2 and candidate in cleaned:
            return candidate, True
    return cleaned, False


def resolve_region_factor(region: str | None, region_factor: float | None, catalog: dict[str, Any]) -> tuple[str, str, float]:
    regions = catalog["regions"]
    if region_factor is not None:
        factor = float(region_factor)
        if not math.isfinite(factor) or factor <= 0:
            raise ValueError(f"region_factor 必须为正数，收到 {region_factor}")
        key = region or "custom"
        label = regions[key]["label"] if key in regions else f"自定义地区系数 ({factor:.2f}x)"
        return key, label, factor
    key = (region or catalog["meta"].get("baseline_region") or "zhejiang_general").strip()
    if key in regions:
        return key, regions[key]["label"], float(regions[key]["factor"])
    for rk, rv in regions.items():
        if key in rv["label"] or rv["label"] in key:
            return rk, rv["label"], float(rv["factor"])
    raise ValueError(f"未知地区代码 '{key}'，可选值：{', '.join(regions.keys())}，或直接提供 region_factor")


def resolve_fee_profile(
    pricing_mode: str = "standard_zhejiang",
    fee_overrides: dict[str, float] | None = None,
    catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cat = catalog or load_cost_catalog()
    profiles = cat["fee_profiles"]
    if pricing_mode not in profiles:
        raise ValueError(f"未知计价模式 '{pricing_mode}'，可选：{', '.join(profiles.keys())}")
    cfg = dict(profiles[pricing_mode])
    cfg["id"] = pricing_mode
    if fee_overrides:
        for key in (
            "measures_rate",
            "management_profit_rate",
            "regulatory_fees_rate",
            "maintenance_1yr_rate",
            "vat_rate",
            "contingency_rate",
        ):
            if key in fee_overrides and fee_overrides[key] is not None:
                val = float(fee_overrides[key])
                if val < 0 or val > 0.5:
                    raise ValueError(f"费率 {key} 超出合理区间 [0, 0.5]: {val}")
                cfg[key] = val
    return cfg


def fee_multipliers(fee_cfg: dict[str, Any]) -> tuple[float, float]:
    """Return (civil_multiplier, planting_multiplier) mapping direct cost to tax+contingency-inclusive total."""
    base_indirect = (
        1.0
        + float(fee_cfg["measures_rate"])
        + float(fee_cfg["management_profit_rate"])
        + float(fee_cfg["regulatory_fees_rate"])
    )
    tax_cont = (1.0 + float(fee_cfg["vat_rate"])) * (1.0 + float(fee_cfg["contingency_rate"]))
    return base_indirect * tax_cont, (base_indirect + float(fee_cfg["maintenance_1yr_rate"])) * tax_cont


def compute_fee_breakdown(
    soil_direct_cny: float,
    planting_direct_cny: float,
    irrigation_direct_cny: float,
    fee_cfg: dict[str, Any],
) -> dict[str, float]:
    soil = _round2(soil_direct_cny)
    plant = _round2(planting_direct_cny)
    irrig = _round2(irrigation_direct_cny)
    direct_total = _round2(soil + plant + irrig)

    measures = _round2(direct_total * float(fee_cfg["measures_rate"]))
    mgmt_profit = _round2(direct_total * float(fee_cfg["management_profit_rate"]))
    maintenance = _round2(plant * float(fee_cfg["maintenance_1yr_rate"]))
    regulatory = _round2(direct_total * float(fee_cfg["regulatory_fees_rate"]))
    pre_tax = _round2(direct_total + measures + mgmt_profit + maintenance + regulatory)
    vat = _round2(pre_tax * float(fee_cfg["vat_rate"]))
    with_tax = _round2(pre_tax + vat)
    contingency = _round2(with_tax * float(fee_cfg["contingency_rate"]))
    grand_total = _round2(with_tax + contingency)
    return {
        "soil_direct_cny": soil,
        "planting_direct_cny": plant,
        "irrigation_direct_cny": irrig,
        "direct_total_cny": direct_total,
        "measures_cny": measures,
        "management_profit_cny": mgmt_profit,
        "maintenance_1yr_cny": maintenance,
        "regulatory_fees_cny": regulatory,
        "pre_tax_total_cny": pre_tax,
        "vat_cny": vat,
        "subtotal_with_tax_cny": with_tax,
        "contingency_cny": contingency,
        "grand_total_cny": grand_total,
    }


def direct_planting_from_total(
    total_budget_cny: float,
    soil_direct_cny: float,
    irrigation_direct_cny: float,
    fee_cfg: dict[str, Any],
) -> float:
    k_civil, k_plant = fee_multipliers(fee_cfg)
    return max(0.0, (total_budget_cny - k_civil * (soil_direct_cny + irrigation_direct_cny)) / k_plant)


def resolve_species_price(
    species_name: str,
    grade: str | None,
    catalog: dict[str, Any],
    region_factor: float = 1.0,
    custom_prices: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve material & installed direct price, spec, crown, and provenance for a species."""
    canonical, matched = normalize_species_name(species_name, catalog)
    species_db = catalog["species_catalog"]
    custom = custom_prices or {}

    entry = species_db.get(canonical)
    if entry is None:
        override = custom.get(species_name) or custom.get(canonical)
        if override is not None:
            if isinstance(override, (int, float)):
                inst = float(override)
                mat = _round2(inst * 0.65)
                override_dict: dict[str, Any] = {}
            else:
                override_dict = override
                inst = float(override_dict.get("installed_price", override_dict.get("unit_price", 0.0)))
                mat = float(override_dict.get("material_price", _round2(inst * 0.65)))
            return {
                "canonical": species_name,
                "matched": False,
                "code": str(override_dict.get("code", "")),
                "scientific": str(override_dict.get("scientific", "")),
                "category": str(override_dict.get("category", "groundcover")),
                "habit": str(override_dict.get("habit", "evergreen")),
                "grade": grade or "standard",
                "spec": str(override_dict.get("spec", "项目自定义规格")),
                "material_price": _round2(mat),
                "installed_price": _round2(inst),
                "crown_m": float(override_dict.get("crown_m", 2.5)),
                "mature_crown_m": float(override_dict.get("mature_crown_m", 4.0)),
                "height_m": float(override_dict.get("height_m", 1.5)),
                "density_m2": float(override_dict.get("density_m2", 25.0)),
                "note": str(override_dict.get("note", "")),
                "price_source": "project_override",
            }
        return {
            "canonical": species_name,
            "matched": False,
            "code": "",
            "scientific": "",
            "category": "groundcover",
            "habit": "evergreen",
            "grade": grade or "standard",
            "spec": "未入库品种（按常规估算兜底）",
            "material_price": _round2(25.0 * region_factor),
            "installed_price": _round2(42.0 * region_factor),
            "crown_m": 0.4,
            "mature_crown_m": 0.6,
            "height_m": 0.35,
            "density_m2": 25.0,
            "note": "未命中基准库，请用 custom_prices 补充实价",
            "price_source": "estimated_fallback",
        }

    if "grades" in entry:
        use_grade = grade if grade in entry["grades"] else "standard"
        grade_data = entry["grades"][use_grade]
        base_mat = float(grade_data["material_price"])
        base_inst = float(grade_data["installed_price"])
        spec = grade_data["spec"]
        crown_m = float(grade_data.get("crown_m", 3.0))
        mature_crown_m = float(grade_data.get("mature_crown_m", crown_m * 1.6))
        height_m = float(grade_data.get("height_m", 4.0))
        density_m2 = 0.0
    else:
        use_grade = entry.get("tier_level", "standard")
        base_mat = float(entry["material_price"])
        base_inst = float(entry["installed_price"])
        spec = entry["spec"]
        crown_m = 0.0
        mature_crown_m = 0.0
        height_m = float(entry.get("height_m", 0.35))
        density_m2 = float(entry.get("density_m2", 1.0))

    override = None
    for key in (f"{species_name}:{use_grade}", f"{canonical}:{use_grade}", species_name, canonical):
        if key in custom:
            override = custom[key]
            break

    if override is not None:
        if isinstance(override, (int, float)):
            inst = float(override)
            ratio = base_mat / base_inst if base_inst > 0 else 0.65
            mat = inst * ratio
        elif isinstance(override, dict):
            inst = float(override.get("installed_price", override.get("unit_price", base_inst * region_factor)))
            ratio = base_mat / base_inst if base_inst > 0 else 0.65
            mat = float(override.get("material_price", inst * ratio))
            if override.get("spec"):
                spec = str(override["spec"])
        else:
            raise ValueError(f"custom_prices['{species_name}'] 应为数字或含 installed_price 的对象")
        source = "project_override"
    else:
        mat = base_mat * region_factor
        inst = base_inst * region_factor
        source = "zhejiang_baseline" if abs(region_factor - 1.0) < 1e-6 else "region_adjusted_baseline"

    return {
        "canonical": canonical,
        "matched": matched,
        "code": entry["code"],
        "scientific": entry["scientific"],
        "category": entry["category"],
        "habit": entry["habit"],
        "grade": use_grade,
        "spec": spec,
        "material_price": _round2(mat),
        "installed_price": _round2(inst),
        "crown_m": crown_m,
        "mature_crown_m": mature_crown_m,
        "height_m": height_m,
        "density_m2": density_m2,
        "note": entry.get("note", ""),
        "price_source": source,
    }


def infer_grade_from_spec(
    category: str,
    spec_text: str = "",
    dbh_text: str = "",
    height_text: str = "",
    crown_text: str = "",
) -> str:
    """Infer nursery stock price grade (economy/standard/boutique/flagship) from Chinese spec strings."""
    combined = f"{spec_text} {dbh_text} {height_text} {crown_text}"
    if any(tok in combined for tok in ("特选", "树王", "老桩", "孤赏", "总胸径")):
        return "flagship"

    nums_dbh = [float(val) for val in re.findall(r"\d+(?:\.\d+)?", str(dbh_text or ""))]
    nums_crown = [float(val) for val in re.findall(r"\d+(?:\.\d+)?", str(crown_text or ""))]
    nums_height = [float(val) for val in re.findall(r"\d+(?:\.\d+)?", str(height_text or ""))]

    if not nums_dbh:
        match = re.search(r"(?:胸径|地径|[DΦφ])\s*[:：]?\s*(\d+(?:\.\d+)?)(?:\s*[-–~]\s*(\d+(?:\.\d+)?))?", combined)
        if match:
            nums_dbh = [float(match.group(1))] + ([float(match.group(2))] if match.group(2) else [])
    if not nums_crown:
        match = re.search(r"(?:冠幅|P)\s*[:：]?\s*(\d+(?:\.\d+)?)(?:\s*[-–~]\s*(\d+(?:\.\d+)?))?", combined)
        if match:
            nums_crown = [float(match.group(1))] + ([float(match.group(2))] if match.group(2) else [])
    if not nums_height:
        match = re.search(r"(?:苗高|株高|H)\s*[:：]?\s*(\d+(?:\.\d+)?)(?:\s*[-–~]\s*(\d+(?:\.\d+)?))?", combined)
        if match:
            nums_height = [float(match.group(1))] + ([float(match.group(2))] if match.group(2) else [])

    avg_dbh = sum(nums_dbh) / len(nums_dbh) if nums_dbh else 0.0
    avg_crown = sum(nums_crown) / len(nums_crown) if nums_crown else 0.0
    avg_height = sum(nums_height) / len(nums_height) if nums_height else 0.0
    if 0 < avg_height <= 20:
        avg_height *= 100.0
    if 0 < avg_crown <= 15:
        avg_crown *= 100.0

    if category in ("backbone_tree", "specimen_tree"):
        if "丛生" in combined and (avg_height >= 750 or avg_crown >= 480):
            return "flagship"
        if avg_dbh >= 21.5:
            return "flagship"
        if avg_dbh >= 17.5:
            return "boutique"
        if avg_dbh >= 13.5:
            return "standard"
        if avg_dbh > 0:
            return "economy"
        if avg_height >= 800 or avg_crown >= 500:
            return "flagship"
        if avg_height >= 650 or avg_crown >= 400:
            return "boutique"
        if avg_height >= 550:
            return "standard"
        return "standard"

    if category == "accent_small_tree":
        if avg_dbh >= 13.0 or avg_crown >= 360:
            return "flagship"
        if avg_dbh >= 10.0 or avg_crown >= 290 or "丛生" in combined:
            return "boutique"
        if avg_dbh >= 7.5 or avg_height >= 280:
            return "standard"
        if avg_dbh > 0 or avg_height > 0:
            return "economy"
        return "standard"

    if category == "shrub_ball":
        if avg_crown >= 145:
            return "flagship"
        if avg_crown >= 120:
            return "boutique"
        if avg_crown >= 95:
            return "standard"
        if avg_crown > 0:
            return "economy"
        return "standard"

    return "standard"


def _shift_grade(grade: str, delta: int) -> str:
    idx = GRADE_ORDER.index(grade) if grade in GRADE_ORDER else 1
    return GRADE_ORDER[max(0, min(len(GRADE_ORDER) - 1, idx + delta))]


def _scene_to_default_tier(scene: str) -> str:
    mapping = {
        "entrance": "core_focus",
        "plaza_focus": "core_focus",
        "flower_border": "core_focus",
        "courtyard": "secondary_focus",
        "open_lawn": "secondary_focus",
        "open": "secondary_focus",
        "waterfront": "secondary_focus",
        "rain_garden": "secondary_focus",
        "roof_garden": "secondary_focus",
        "street": "general_support",
        "woodland": "general_support",
        "buffer": "economy_buffer",
    }
    return mapping.get(scene, "general_support")


def resolve_zones(
    *,
    total_area_m2: float | None = None,
    zones: list[dict[str, Any]] | None = None,
    project_type: str = "residential_community",
    soil_condition: str = "normal",
    irrigation: str = "none",
    focus_area_ratio: float | None = None,
    brief_path: str | Path | None = None,
    catalog: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], float, dict[str, Any]]:
    """Build normalized, validated zone definitions from explicit zones, a site brief, or project template."""
    cat = catalog or load_cost_catalog()
    if project_type not in cat["project_types"]:
        raise ValueError(f"未知项目类型 '{project_type}'，可选：{', '.join(cat['project_types'].keys())}")
    if soil_condition not in cat["soil_conditions"]:
        raise ValueError(f"未知土壤基底条件 '{soil_condition}'，可选：{', '.join(cat['soil_conditions'].keys())}")
    if irrigation not in cat["irrigation_options"]:
        raise ValueError(f"未知喷灌选项 '{irrigation}'，可选：{', '.join(cat['irrigation_options'].keys())}")

    pt_spec = cat["project_types"][project_type]
    raw_zones: list[dict[str, Any]] = []

    if brief_path is not None and not zones:
        brief = json.loads(Path(brief_path).read_text(encoding="utf-8-sig"))
        if "sites" in brief and isinstance(brief["sites"], list):
            try:
                from shapely.geometry import shape as shapely_shape
            except ImportError as exc:
                raise RuntimeError("解析 GeoJSON 场地简报需要 shapely") from exc
            for idx, site in enumerate(brief["sites"], start=1):
                poly = shapely_shape(site["boundary"])
                area = float(poly.area)
                if area <= 0:
                    continue
                scene = str(site.get("scene") or "courtyard")
                tier = str(site.get("tier") or _scene_to_default_tier(scene))
                raw_zones.append(
                    {
                        "id": str(site.get("id") or f"Z{idx}"),
                        "name": str(site.get("name") or site.get("id") or f"分区{idx}"),
                        "area_m2": area,
                        "tier": tier,
                        "scene": scene,
                        "light": str(site.get("light") or "sun"),
                        "water": str(site.get("water") or ("alternating" if scene in ("rain_garden", "waterfront") else "fresh")),
                        "soil_condition": str(site.get("soil_condition") or soil_condition),
                        "irrigation": str(site.get("irrigation") or irrigation),
                        "season_focus": list(site.get("season_focus") or ["spring", "autumn"]),
                        "max_height_m": site.get("max_height_m"),
                    }
                )
        elif "zones" in brief and isinstance(brief["zones"], list):
            raw_zones = list(brief["zones"])
            if total_area_m2 is None and brief.get("total_area_m2"):
                total_area_m2 = float(brief["total_area_m2"])

    if zones:
        raw_zones = [dict(zone) for zone in zones]

    if not raw_zones:
        if total_area_m2 is None or float(total_area_m2) <= 0:
            raise ValueError("必须提供正数 total_area_m2，或提供包含面积的 zones / brief_path")
        total_area = float(total_area_m2)
        template = [dict(zone) for zone in pt_spec["default_zones"]]
        if focus_area_ratio is not None:
            fr = float(focus_area_ratio)
            if not (0.05 <= fr <= 0.85):
                raise ValueError(f"focus_area_ratio 应在 [0.05, 0.85] 区间，收到 {fr}")
            focus_idx = [idx for idx, zone in enumerate(template) if zone["tier"] == "core_focus"]
            other_idx = [idx for idx, zone in enumerate(template) if zone["tier"] != "core_focus"]
            if focus_idx and other_idx:
                old_focus = sum(template[idx]["area_share"] for idx in focus_idx)
                old_other = sum(template[idx]["area_share"] for idx in other_idx)
                for idx in focus_idx:
                    template[idx]["area_share"] = fr * template[idx]["area_share"] / old_focus
                for idx in other_idx:
                    template[idx]["area_share"] = (1.0 - fr) * template[idx]["area_share"] / old_other
        shares = [float(zone["area_share"]) for zone in template]
        areas = _reconcile_rounded([total_area * share / sum(shares) for share in shares], total_area, digits=2)
        for zone, area_val in zip(template, areas):
            zone["area_m2"] = area_val
            raw_zones.append(zone)
    else:
        has_areas = all("area_m2" in zone and zone["area_m2"] is not None for zone in raw_zones)
        has_shares = all("area_share" in zone and zone["area_share"] is not None for zone in raw_zones)
        if not has_areas:
            if has_shares and total_area_m2 and float(total_area_m2) > 0:
                shares = [float(zone["area_share"]) for zone in raw_zones]
                if any(share <= 0 for share in shares):
                    raise ValueError("各分区 area_share 必须大于 0")
                total_area = float(total_area_m2)
                areas = _reconcile_rounded([total_area * share / sum(shares) for share in shares], total_area, digits=2)
                for zone, area_val in zip(raw_zones, areas):
                    zone["area_m2"] = area_val
            else:
                raise ValueError("自定义 zones 必须提供每区 area_m2，或同时提供 area_share 与 total_area_m2")

    zone_tiers = cat["zone_tiers"]
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, zone in enumerate(raw_zones, start=1):
        area = _round2(float(zone["area_m2"]))
        if area <= 0:
            raise ValueError(f"分区 {zone.get('id', idx)} 面积必须大于 0")
        zone_id = str(zone.get("id") or f"Z{idx}")
        if zone_id in seen_ids:
            raise ValueError(f"分区 id 必须唯一，重复值: {zone_id}")
        seen_ids.add(zone_id)
        tier = str(zone.get("tier") or _scene_to_default_tier(str(zone.get("scene") or "courtyard")))
        if tier not in zone_tiers:
            raise ValueError(f"分区 {zone.get('id', idx)} 的 tier '{tier}' 无效，可选：{', '.join(zone_tiers.keys())}")
        z_soil = str(zone.get("soil_condition") or soil_condition)
        if z_soil not in cat["soil_conditions"]:
            raise ValueError(f"分区 {zone.get('id', idx)} 的 soil_condition '{z_soil}' 无效")
        z_irrig = str(zone.get("irrigation") or irrigation)
        if z_irrig not in cat["irrigation_options"]:
            raise ValueError(f"分区 {zone.get('id', idx)} 的 irrigation '{z_irrig}' 无效")
        scene = str(zone.get("scene") or ("roof_garden" if z_soil == "roof_slab" else "courtyard"))
        weight = float(zone.get("weight") if zone.get("weight") is not None else zone_tiers[tier]["default_weight"])
        if weight <= 0:
            raise ValueError(f"分区 {zone.get('id', idx)} 的权重必须大于 0")
        normalized.append(
            {
                "id": zone_id,
                "name": str(zone.get("name") or zone.get("id") or f"分区{idx}"),
                "tier": tier,
                "tier_label": zone_tiers[tier]["label"],
                "scene": scene,
                "area_m2": area,
                "weight": weight,
                "light": str(zone.get("light") or ("shade" if tier == "economy_buffer" else "sun")),
                "water": str(zone.get("water") or ("alternating" if scene in ("rain_garden", "waterfront") else "fresh")),
                "soil_condition": z_soil,
                "irrigation": z_irrig,
                "season_focus": list(zone.get("season_focus") or (list(SEASONS) if tier == "core_focus" else ["spring", "autumn"])),
                "max_height_m": zone.get("max_height_m"),
                "target_trees": zone.get("target_trees"),
            }
        )

    return normalized, _round2(sum(zone["area_m2"] for zone in normalized)), pt_spec


def _zone_tree_density_bounds(zone: dict[str, Any], catalog: dict[str, Any]) -> tuple[float, float, float]:
    """Return (min_per_100m2, target_per_100m2, max_per_100m2) accounting for tier, scene & roof slab."""
    tier_spec = catalog["zone_tiers"][zone["tier"]]
    d_min = float(tier_spec["trees_per_100m2"]["min"])
    d_tgt = float(tier_spec["trees_per_100m2"]["target"])
    d_max = float(tier_spec["trees_per_100m2"]["max"])
    mod = catalog["scene_modifiers"].get(zone["scene"], {})
    cap = mod.get("tree_density_cap_per_100m2")
    if zone["soil_condition"] == "roof_slab":
        roof_cap = catalog["scene_modifiers"]["roof_garden"]["tree_density_cap_per_100m2"]
        cap = min(cap, roof_cap) if cap is not None else roof_cap
    if cap is not None:
        d_max = min(d_max, float(cap))
        d_tgt = min(d_tgt, d_max * 0.85)
        d_min = min(d_min, d_tgt * 0.65)
    if zone.get("max_height_m") is not None and float(zone["max_height_m"]) < 2.2:
        return 0.0, 0.0, 0.0
    return d_min, d_tgt, d_max


def _zone_ground_splits(zone: dict[str, Any], grade: str, catalog: dict[str, Any], bare_floor: bool = False) -> dict[str, float]:
    """Compute normalized ground-layer shares summing strictly to 1.0."""
    if bare_floor:
        if zone["scene"] == "rain_garden":
            return {"lawn": 0.0, "groundcover": 1.0, "shrub_mass": 0.0, "flower_border": 0.0}
        if zone["soil_condition"] == "roof_slab":
            return {"lawn": 0.35, "groundcover": 0.65, "shrub_mass": 0.0, "flower_border": 0.0}
        if zone["light"] == "shade":
            return {"lawn": 0.15, "groundcover": 0.85, "shrub_mass": 0.0, "flower_border": 0.0}
        return {"lawn": 0.65, "groundcover": 0.35, "shrub_mass": 0.0, "flower_border": 0.0}

    tier_spec = catalog["zone_tiers"][zone["tier"]]
    splits = dict(tier_spec["ground_splits"][grade])
    mod = catalog["scene_modifiers"].get(zone["scene"], {})

    if "min_lawn_share" in mod and splits["lawn"] < mod["min_lawn_share"]:
        needed = float(mod["min_lawn_share"]) - splits["lawn"]
        splits["lawn"] = float(mod["min_lawn_share"])
        others = [key for key in ("groundcover", "shrub_mass", "flower_border") if splits[key] > 0]
        other_sum = sum(splits[key] for key in others)
        if other_sum > 0:
            for key in others:
                splits[key] = max(0.0, splits[key] - needed * splits[key] / other_sum)
    if "max_lawn_share" in mod and splits["lawn"] > mod["max_lawn_share"]:
        excess = splits["lawn"] - float(mod["max_lawn_share"])
        splits["lawn"] = float(mod["max_lawn_share"])
        splits["groundcover"] += excess * 0.70
        splits["shrub_mass"] += excess * 0.30
    if "max_flower_share" in mod and splits["flower_border"] > mod["max_flower_share"]:
        excess = splits["flower_border"] - float(mod["max_flower_share"])
        splits["flower_border"] = float(mod["max_flower_share"])
        splits["groundcover"] += excess
    if "min_flower_share" in mod and splits["flower_border"] < mod["min_flower_share"]:
        needed = float(mod["min_flower_share"]) - splits["flower_border"]
        splits["flower_border"] = float(mod["min_flower_share"])
        others = [key for key in ("lawn", "groundcover", "shrub_mass") if splits[key] > 0]
        other_sum = sum(splits[key] for key in others)
        if other_sum > 0:
            for key in others:
                splits[key] = max(0.0, splits[key] - needed * splits[key] / other_sum)
    if zone["light"] == "shade" and splits["lawn"] > 0.15:
        excess = splits["lawn"] - 0.15
        splits["lawn"] = 0.15
        splits["groundcover"] += excess * 0.8
        splits["shrub_mass"] += excess * 0.2
    if zone["scene"] == "rain_garden":
        splits["lawn"] = min(splits["lawn"], 0.05)
        splits["shrub_mass"] = min(splits["shrub_mass"], 0.10)
        if grade in ("standard", "boutique", "flagship"):
            splits["flower_border"] = max(splits["flower_border"], 0.22)
        splits["groundcover"] = max(0.0, 1.0 - splits["lawn"] - splits["shrub_mass"] - splits["flower_border"])
    if zone.get("max_height_m") is not None and float(zone["max_height_m"]) < 0.6:
        excess = splits["shrub_mass"] + splits["flower_border"]
        splits["shrub_mass"] = 0.0
        splits["flower_border"] = 0.0
        splits["groundcover"] += excess

    total_s = sum(splits.values())
    if total_s <= 0:
        return {"lawn": 0.5, "groundcover": 0.5, "shrub_mass": 0.0, "flower_border": 0.0}
    return {key: val / total_s for key, val in splits.items()}


def _pick_ground_species(
    zone: dict[str, Any],
    layer: str,
    grade: str,
    catalog: dict[str, Any],
    extreme_economy: bool = False,
) -> list[tuple[str, float]]:
    """Pick 1-3 ecologically suitable species & relative shares for a ground layer."""
    light = zone["light"]
    water = zone["water"]
    shallow = zone["soil_condition"] == "roof_slab" or zone["scene"] == "roof_garden"
    max_h = zone.get("max_height_m")

    if layer == "lawn":
        if extreme_economy:
            return [("经济籽播护坡草坪", 1.0)]
        if zone["tier"] == "core_focus" and grade in ("boutique", "flagship"):
            return [("混播果岭精品草坪", 1.0)]
        if zone["scene"] in ("open_lawn", "open"):
            return [("结缕草", 1.0)]
        return [("马尼拉草", 1.0)]

    if layer == "flower_border":
        if water in ("wet", "alternating") or zone["scene"] in ("rain_garden", "waterfront"):
            return [("耐湿生态花境（雨水/滨水型）", 1.0)]
        if zone["tier"] == "core_focus" and grade in ("boutique", "flagship"):
            return [("精品示范区多季花境（高配型）", 1.0)]
        return [("自然式四季宿根花境（标准型）", 1.0)]

    if layer == "groundcover":
        if shallow and zone["tier"] == "economy_buffer":
            return [("佛甲草", 1.0)]
        if water in ("wet", "alternating") or zone["scene"] in ("rain_garden", "waterfront"):
            if light == "shade":
                return [("石菖蒲", 0.55), ("花叶石菖蒲", 0.45)]
            if zone["scene"] == "rain_garden":
                return [("灯心草", 0.35), ("鸢尾", 0.35), ("花叶石菖蒲", 0.30)]
            return [("花叶石菖蒲", 0.45), ("鸢尾", 0.35), ("细叶芒", 0.20)]
        if extreme_economy or zone["tier"] == "economy_buffer":
            if light == "shade":
                return [("麦冬", 0.65), ("沿阶草", 0.35)]
            return [("麦冬", 0.70), ("阔叶麦冬", 0.30)]
        if light == "shade":
            if grade in ("boutique", "flagship"):
                return [("沿阶草", 0.40), ("吉祥草", 0.35), ("大吴风草", 0.25)]
            return [("阔叶麦冬", 0.55), ("沿阶草", 0.45)]
        if zone["tier"] == "core_focus":
            if grade in ("boutique", "flagship"):
                return [("阔叶麦冬", 0.45), ("百子莲", 0.30), ("矮生萱草", 0.25)]
            return [("阔叶麦冬", 0.55), ("矮生萱草", 0.25), ("紫花地丁", 0.20)]
        if max_h is not None and float(max_h) <= 0.42:
            return [("阔叶麦冬", 0.65), ("紫花地丁", 0.35)]
        return [("阔叶麦冬", 0.60), ("沿阶草", 0.25), ("鸢尾", 0.15)]

    if layer == "shrub_mass":
        if light == "shade":
            if grade in ("boutique", "flagship"):
                return [("茶梅", 0.50), ("山茶", 0.30), ("八角金盘", 0.20)]
            return [("茶梅", 0.60), ("八角金盘", 0.40)]
        if extreme_economy or zone["tier"] in ("economy_buffer", "general_support"):
            if grade == "economy":
                return [("红叶石楠", 0.55), ("海桐", 0.45)]
            return [("金森女贞", 0.45), ("海桐", 0.35), ("红叶石楠", 0.20)]
        if zone["tier"] == "core_focus":
            if grade in ("boutique", "flagship"):
                return [("茶梅", 0.38), ("毛鹃", 0.34), ("银姬小蜡", 0.28)]
            return [("毛鹃", 0.40), ("茶梅", 0.35), ("银姬小蜡", 0.25)]
        return [("银姬小蜡", 0.40), ("毛鹃", 0.35), ("金森女贞", 0.25)]

    return [("阔叶麦冬", 1.0)]


def _select_site_keystone_palette(project_type: str) -> dict[str, list[str]]:
    """Establish unified project-level keystone/backbone/accent species (60/30/10 coherence)."""
    palettes = {
        "residential_community": {
            "evergreen_big": ["香樟", "广玉兰"],
            "deciduous_big": ["朴树", "榉树", "黄山栾树", "无患子"],
            "specimen": ["朴树", "榉树", "造型罗汉松", "香樟"],
            "small_tree": ["桂花", "鸡爪槭", "早樱（染井吉野）", "紫薇", "红梅"],
            "shrub_ball": ["海桐球", "茶梅球", "龟甲冬青球", "亮金女贞球"],
        },
        "public_park": {
            "evergreen_big": ["香樟", "广玉兰", "雪松"],
            "deciduous_big": ["朴树", "榉树", "乌桕", "枫香", "无患子", "银杏"],
            "specimen": ["朴树", "银杏", "乌桕", "榉树"],
            "small_tree": ["早樱（染井吉野）", "桂花", "鸡爪槭", "紫薇", "垂丝海棠"],
            "shrub_ball": ["海桐球", "茶梅球", "亮金女贞球", "红叶石楠球"],
        },
        "show_zone": {
            "evergreen_big": ["香樟", "广玉兰"],
            "deciduous_big": ["朴树", "榉树", "乌桕", "银杏"],
            "specimen": ["造型罗汉松", "朴树", "乌桕", "银杏"],
            "small_tree": ["鸡爪槭", "桂花", "早樱（染井吉野）", "红梅", "紫薇"],
            "shrub_ball": ["茶梅球", "龟甲冬青球", "无刺枸骨球", "海桐球"],
        },
        "street_greenbelt": {
            "evergreen_big": ["香樟", "广玉兰"],
            "deciduous_big": ["榉树", "黄山栾树", "银杏", "无患子"],
            "specimen": ["银杏", "榉树", "朴树"],
            "small_tree": ["桂花", "紫薇", "早樱（染井吉野）", "红梅"],
            "shrub_ball": ["海桐球", "红叶石楠球", "亮金女贞球", "龟甲冬青球"],
        },
        "campus_commercial": {
            "evergreen_big": ["香樟", "广玉兰"],
            "deciduous_big": ["银杏", "榉树", "朴树", "黄山栾树", "无患子"],
            "specimen": ["银杏", "朴树", "榉树", "造型罗汉松"],
            "small_tree": ["桂花", "早樱（染井吉野）", "鸡爪槭", "紫薇", "紫玉兰"],
            "shrub_ball": ["海桐球", "龟甲冬青球", "茶梅球", "亮金女贞球"],
        },
        "temporary_green": {
            "evergreen_big": ["香樟", "广玉兰"],
            "deciduous_big": ["黄山栾树", "无患子", "朴树", "榉树"],
            "specimen": ["朴树", "银杏", "香樟"],
            "small_tree": ["桂花", "紫薇", "垂丝海棠", "鸡爪槭"],
            "shrub_ball": ["红叶石楠球", "海桐球", "亮金女贞球"],
        },
    }
    return palettes.get(project_type, palettes["residential_community"])


def _estimate_ground_layer_cost(
    zone: dict[str, Any],
    grade: str,
    catalog: dict[str, Any],
    region_factor: float,
    custom_prices: dict[str, Any] | None,
    *,
    bare_floor: bool = False,
    extreme_economy: bool = False,
) -> tuple[float, list[dict[str, Any]], dict[str, float]]:
    """Compute exact area split, ground species items, and total direct cost for a zone's ground layers."""
    splits = _zone_ground_splits(zone, grade, catalog, bare_floor=bare_floor)
    area_m2 = zone["area_m2"]
    layer_keys = list(GROUND_CATEGORIES)
    raw_areas = [area_m2 * splits[key] for key in layer_keys]
    exact_areas = _reconcile_rounded(raw_areas, area_m2, digits=2)
    layer_areas = dict(zip(layer_keys, exact_areas))

    items: list[dict[str, Any]] = []
    total_cost = 0.0
    for layer in layer_keys:
        layer_area = layer_areas[layer]
        if layer_area <= 0.0:
            continue
        picks = _pick_ground_species(zone, layer, grade, catalog, extreme_economy=extreme_economy)
        shares = [weight for _, weight in picks]
        sub_areas = _reconcile_rounded([layer_area * weight / sum(shares) for weight in shares], layer_area, digits=2)
        for (sp_name, _), sp_area in zip(picks, sub_areas):
            if sp_area <= 0.0:
                continue
            priced = resolve_species_price(sp_name, grade, catalog, region_factor, custom_prices)
            cost = _round2(sp_area * priced["installed_price"])
            total_cost = _round2(total_cost + cost)
            items.append(
                {
                    "zone_id": zone["id"],
                    "zone_name": zone["name"],
                    "zone_tier": zone["tier"],
                    "category": layer,
                    "species": priced["canonical"],
                    "code": priced.get("code", ""),
                    "scientific": priced.get("scientific", ""),
                    "habit": priced.get("habit", "evergreen"),
                    "grade": priced["grade"],
                    "spec": priced["spec"],
                    "unit": "m²",
                    "quantity": sp_area,
                    "density_m2": priced["density_m2"],
                    "estimated_plants": int(math.ceil(sp_area * priced["density_m2"])) if priced["density_m2"] > 1 else 0,
                    "material_price": priced["material_price"],
                    "installed_price": priced["installed_price"],
                    "direct_cost_cny": cost,
                    "crown_m": 0.0,
                    "mature_crown_m": 0.0,
                    "price_source": priced["price_source"],
                    "note": priced.get("note", ""),
                }
            )
    return total_cost, items, layer_areas


def _pick_woody_species_counts(
    zone: dict[str, Any],
    n_specimen: int,
    n_backbone: int,
    n_small: int,
    n_balls: int,
    grades_by_role: dict[str, str],
    evergreen_ratio: float,
    site_palette: dict[str, list[str]],
    catalog: dict[str, Any],
    region_factor: float,
    custom_prices: dict[str, Any] | None,
) -> tuple[float, list[dict[str, Any]]]:
    """Allocate concrete species across specimen, backbone, small trees, and shrub balls."""
    shallow = zone["soil_condition"] == "roof_slab" or zone["scene"] == "roof_garden"
    water = zone["water"]
    light = zone["light"]
    is_wet = water in ("wet", "alternating") or zone["scene"] in ("rain_garden", "waterfront")

    if shallow:
        n_small += n_backbone
        n_backbone = 0

    items: list[dict[str, Any]] = []
    total_cost = 0.0

    def _add_alloc(category: str, species_counts: list[tuple[str, int]], grade: str, custom_note: str = "") -> None:
        nonlocal total_cost
        for sp_name, qty in species_counts:
            if qty <= 0:
                continue
            priced = resolve_species_price(sp_name, grade, catalog, region_factor, custom_prices)
            cost = _round2(qty * priced["installed_price"])
            total_cost = _round2(total_cost + cost)
            items.append(
                {
                    "zone_id": zone["id"],
                    "zone_name": zone["name"],
                    "zone_tier": zone["tier"],
                    "category": category,
                    "species": priced["canonical"],
                    "code": priced.get("code", ""),
                    "scientific": priced.get("scientific", ""),
                    "habit": priced.get("habit", "deciduous"),
                    "grade": priced["grade"],
                    "spec": priced["spec"],
                    "unit": "株",
                    "quantity": int(qty),
                    "density_m2": 0.0,
                    "estimated_plants": int(qty),
                    "material_price": priced["material_price"],
                    "installed_price": priced["installed_price"],
                    "direct_cost_cny": cost,
                    "crown_m": priced["crown_m"],
                    "mature_crown_m": priced["mature_crown_m"],
                    "price_source": priced["price_source"],
                    "note": custom_note or priced.get("note", ""),
                }
            )

    if n_specimen > 0:
        spec_grade = grades_by_role["specimen_tree"]
        if shallow:
            candidates = ["造型罗汉松", "杨梅"] if spec_grade in ("boutique", "flagship") else ["杨梅", "枇杷"]
        elif is_wet:
            candidates = ["乌桕", "朴树"]
        else:
            candidates = list(site_palette["specimen"])
            if not (zone["tier"] == "core_focus" and spec_grade in ("boutique", "flagship")):
                candidates = [cand for cand in candidates if cand != "造型罗汉松"] or ["朴树", "榉树"]
        chosen = candidates[: (2 if n_specimen >= 4 else 1)]
        _add_alloc("specimen_tree", list(zip(chosen, _apportion_int(n_specimen, [0.65, 0.35][: len(chosen)]))), spec_grade, "重点节点主景/孤植特选骨架")

    if n_backbone > 0:
        bb_grade = grades_by_role["backbone_tree"]
        if is_wet:
            ev_count = int(round(n_backbone * min(evergreen_ratio, 0.25)))
            dec_count = n_backbone - ev_count
            ev_cands = ["香樟"]
            dec_cands = ["乌桕", "落羽杉", "朴树"]
        else:
            ev_count = int(round(n_backbone * evergreen_ratio))
            dec_count = n_backbone - ev_count
            ev_cands = list(site_palette["evergreen_big"])
            dec_cands = list(site_palette["deciduous_big"])
            if zone["tier"] in ("general_support", "economy_buffer") or bb_grade == "economy":
                dec_cands = [sp for sp in ("黄山栾树", "无患子", "朴树", "榉树") if sp in catalog["species_catalog"]]

        if ev_count > 0:
            ev_chosen = ev_cands[: (2 if ev_count >= 5 else 1)]
            _add_alloc("backbone_tree", list(zip(ev_chosen, _apportion_int(ev_count, [0.72, 0.28][: len(ev_chosen)]))), bb_grade)
        if dec_count > 0:
            dec_chosen = dec_cands[: (3 if dec_count >= 10 else (2 if dec_count >= 4 else 1))]
            _add_alloc("backbone_tree", list(zip(dec_chosen, _apportion_int(dec_count, [0.55, 0.30, 0.15][: len(dec_chosen)]))), bb_grade)

    if n_small > 0:
        sm_grade = grades_by_role["accent_small_tree"]
        sm_cands = list(site_palette["small_tree"])
        if light == "shade":
            sm_cands = ["鸡爪槭", "桂花", "紫玉兰"]
        elif zone["tier"] in ("general_support", "economy_buffer") and sm_grade == "economy":
            sm_cands = ["桂花", "紫薇", "垂丝海棠"]
        num_sp = min(len(sm_cands), 4 if (zone["tier"] == "core_focus" and n_small >= 8) else (3 if n_small >= 6 else (2 if n_small >= 3 else 1)))
        sm_chosen = sm_cands[:num_sp]
        _add_alloc("accent_small_tree", list(zip(sm_chosen, _apportion_int(n_small, [0.38, 0.28, 0.20, 0.14][:num_sp]))), sm_grade)

    if n_balls > 0:
        ball_grade = grades_by_role["shrub_ball"]
        ball_cands = list(site_palette["shrub_ball"])
        if zone["tier"] in ("general_support", "economy_buffer"):
            ball_cands = ["红叶石楠球", "海桐球", "亮金女贞球"]
        num_b = min(len(ball_cands), 3 if n_balls >= 9 else (2 if n_balls >= 4 else 1))
        b_chosen = ball_cands[:num_b]
        _add_alloc("shrub_ball", list(zip(b_chosen, _apportion_int(n_balls, [0.45, 0.35, 0.20][:num_b]))), ball_grade)

    return total_cost, items


def compute_zone_bounds(
    zone: dict[str, Any],
    site_palette: dict[str, list[str]],
    evergreen_ratio: float,
    fee_cfg: dict[str, Any],
    region_factor: float,
    custom_prices: dict[str, Any] | None,
    catalog: dict[str, Any],
) -> dict[str, float]:
    """Compute exact bare-cover floor, minimum viable budget, standard reference, and physical ceiling."""
    area = zone["area_m2"]
    soil_direct = _round2(area * float(catalog["soil_conditions"][zone["soil_condition"]]["unit_price_cny_m2"]) * region_factor)
    irrig_direct = _round2(area * float(catalog["irrigation_options"][zone["irrigation"]]["unit_price_cny_m2"]) * region_factor)
    k_civil, k_plant = fee_multipliers(fee_cfg)

    d_min, d_tgt, d_max = _zone_tree_density_bounds(zone, catalog)
    tier_spec = catalog["zone_tiers"][zone["tier"]]
    b_min = float(tier_spec["shrub_balls_per_100m2"]["min"])
    b_max = float(tier_spec["shrub_balls_per_100m2"]["max"])

    bare_ground_cost, _, _ = _estimate_ground_layer_cost(
        zone, "economy", catalog, region_factor, custom_prices, bare_floor=True, extreme_economy=True
    )
    bare_floor_total = _round2(k_civil * (soil_direct + irrig_direct) + k_plant * bare_ground_cost)

    min_trees = int(round(area / 100.0 * d_min))
    if area >= 40.0 and d_min > 0 and min_trees == 0:
        min_trees = 1
    min_small = int(round(min_trees * float(tier_spec["small_tree_share"]) * 0.6))
    min_big = max(0, min_trees - min_small)
    min_balls = int(round(area / 100.0 * b_min * 0.5)) if zone["tier"] == "core_focus" else 0
    min_woody_cost, _ = _pick_woody_species_counts(
        zone, 0, min_big, min_small, min_balls,
        {"specimen_tree": "economy", "backbone_tree": "economy", "accent_small_tree": "economy", "shrub_ball": "economy"},
        evergreen_ratio, site_palette, catalog, region_factor, custom_prices,
    )
    min_viable_total = _round2(k_civil * (soil_direct + irrig_direct) + k_plant * (bare_ground_cost + min_woody_cost))

    std_grade = _shift_grade("standard", int(tier_spec["grade_bias"]))
    std_ground_cost, _, _ = _estimate_ground_layer_cost(zone, std_grade, catalog, region_factor, custom_prices)
    tgt_trees = int(round(area / 100.0 * d_tgt))
    small_share = float(catalog["scene_modifiers"].get(zone["scene"], {}).get("small_tree_share_override", tier_spec["small_tree_share"]))
    std_small = int(round(tgt_trees * small_share))
    std_big_total = max(0, tgt_trees - std_small)
    spec_share = float(tier_spec["specimen_share_of_big_trees"]) * float(
        catalog["scene_modifiers"].get(zone["scene"], {}).get("specimen_boost", 1.0)
    )
    std_spec = int(round(std_big_total * min(0.45, spec_share))) if zone["tier"] in ("core_focus", "secondary_focus") else 0
    std_bb = max(0, std_big_total - std_spec)
    std_balls = int(round(area / 100.0 * float(tier_spec["shrub_balls_per_100m2"]["target"])))
    std_woody_cost, _ = _pick_woody_species_counts(
        zone, std_spec, std_bb, std_small, std_balls,
        {
            "specimen_tree": _shift_grade(std_grade, 1) if zone["tier"] == "core_focus" else std_grade,
            "backbone_tree": std_grade,
            "accent_small_tree": std_grade,
            "shrub_ball": std_grade,
        },
        evergreen_ratio, site_palette, catalog, region_factor, custom_prices,
    )
    std_total = _round2(k_civil * (soil_direct + irrig_direct) + k_plant * (std_ground_cost + std_woody_cost))

    ceil_grade = "flagship" if zone["tier"] in ("core_focus", "secondary_focus") else "boutique"
    ceil_ground_cost, _, _ = _estimate_ground_layer_cost(zone, ceil_grade, catalog, region_factor, custom_prices)
    max_trees = int(round(area / 100.0 * d_max))
    if area >= 40.0 and d_max > 0 and max_trees == 0:
        max_trees = 1
    max_small = int(round(max_trees * small_share))
    max_big_total = max(0, max_trees - max_small)
    max_spec = int(round(max_big_total * min(0.50, spec_share * 1.15))) if zone["tier"] in ("core_focus", "secondary_focus") else 0
    max_bb = max(0, max_big_total - max_spec)
    max_balls = int(round(area / 100.0 * b_max))
    ceil_woody_cost, _ = _pick_woody_species_counts(
        zone, max_spec, max_bb, max_small, max_balls,
        {"specimen_tree": ceil_grade, "backbone_tree": ceil_grade, "accent_small_tree": ceil_grade, "shrub_ball": ceil_grade},
        evergreen_ratio, site_palette, catalog, region_factor, custom_prices,
    )
    ceiling_total = _round2(k_civil * (soil_direct + irrig_direct) + k_plant * (ceil_ground_cost + ceil_woody_cost))

    return {
        "soil_direct_cny": soil_direct,
        "irrigation_direct_cny": irrig_direct,
        "bare_cover_floor_cny": bare_floor_total,
        "minimum_viable_budget_cny": min_viable_total,
        "standard_reference_budget_cny": max(min_viable_total, std_total),
        "physical_ceiling_budget_cny": max(min_viable_total, std_total, ceiling_total),
        "min_trees": min_trees,
        "target_trees": tgt_trees,
        "max_trees": max_trees,
        "min_balls": min_balls,
        "target_balls": std_balls,
        "max_balls": max_balls,
    }


def allocate_zone_budgets(
    zones: list[dict[str, Any]],
    bounds_list: list[dict[str, float]],
    total_softscape_budget: float,
) -> tuple[list[float], str, float, float]:
    """Constrained weighted water-filling: guarantees floor <= alloc <= ceiling while concentrating surplus on focus zones."""
    count = len(zones)
    floors = [bnd["minimum_viable_budget_cny"] for bnd in bounds_list]
    ceilings = [bnd["physical_ceiling_budget_cny"] for bnd in bounds_list]
    total_floor = sum(floors)
    total_ceiling = sum(ceilings)

    if total_softscape_budget < total_floor - 0.01:
        ratio = total_softscape_budget / total_floor if total_floor > 0 else 0.0
        alloc = _reconcile_rounded([fl * ratio for fl in floors], total_softscape_budget, digits=2)
        return alloc, "under_minimum_floor", _round2(total_floor - total_softscape_budget), 0.0

    if total_softscape_budget >= total_ceiling - 0.01:
        alloc = [_round2(ceil_val) for ceil_val in ceilings]
        surplus = _round2(max(0.0, total_softscape_budget - sum(alloc)))
        status = "surplus_available" if surplus > max(50.0, total_softscape_budget * 0.01) else "within_budget"
        return alloc, status, 0.0, surplus

    weights = [zone["area_m2"] * zone["weight"] for zone in zones]
    alloc = [0.0] * count
    locked = [False] * count
    remaining = float(total_softscape_budget)

    for _ in range(count + 2):
        unlocked = [idx for idx in range(count) if not locked[idx]]
        if not unlocked:
            break
        weight_sum = sum(weights[idx] for idx in unlocked)
        changed = False
        for idx in unlocked:
            ideal = remaining * weights[idx] / weight_sum
            if ideal < floors[idx] - 1e-6:
                alloc[idx] = floors[idx]
                locked[idx] = True
                remaining -= floors[idx]
                changed = True
            elif ideal > ceilings[idx] + 1e-6:
                alloc[idx] = ceilings[idx]
                locked[idx] = True
                remaining -= ceilings[idx]
                changed = True
        if not changed:
            for idx in unlocked:
                alloc[idx] = remaining * weights[idx] / weight_sum
            break

    return _reconcile_rounded(alloc, total_softscape_budget, digits=2), "within_budget", 0.0, 0.0


def _zone_plan_for_budget(
    zone: dict[str, Any],
    budget_cny: float,
    bounds: dict[str, float],
    site_palette: dict[str, list[str]],
    evergreen_ratio: float,
    fee_cfg: dict[str, Any],
    region_factor: float,
    custom_prices: dict[str, Any] | None,
    catalog: dict[str, Any],
) -> dict[str, Any]:
    """Build the highest feasible planting plan without silently exceeding a zone budget."""
    minimum = float(bounds["minimum_viable_budget_cny"])
    standard = float(bounds["standard_reference_budget_cny"])
    ceiling = float(bounds["physical_ceiling_budget_cny"])
    if budget_cny <= minimum + 0.01:
        quality_ratio = 0.0
    elif budget_cny >= ceiling - 0.01:
        quality_ratio = 1.0
    else:
        quality_ratio = (budget_cny - minimum) / max(1.0, ceiling - minimum)

    tree_count = int(round(bounds["min_trees"] + (bounds["max_trees"] - bounds["min_trees"]) * quality_ratio))
    tree_count = max(int(bounds["min_trees"]), min(int(bounds["max_trees"]), tree_count))
    ball_count = int(round(bounds["min_balls"] + (bounds["max_balls"] - bounds["min_balls"]) * quality_ratio))
    ball_count = max(int(bounds["min_balls"]), min(int(bounds["max_balls"]), ball_count))

    tier = catalog["zone_tiers"][zone["tier"]]
    small_share = float(catalog["scene_modifiers"].get(zone["scene"], {}).get("small_tree_share_override", tier["small_tree_share"]))
    spec_share = float(tier["specimen_share_of_big_trees"]) * float(catalog["scene_modifiers"].get(zone["scene"], {}).get("specimen_boost", 1.0))
    small_count = int(round(tree_count * small_share))
    big_count = max(0, tree_count - small_count)
    specimen_count = int(round(big_count * min(0.45, spec_share))) if zone["tier"] in ("core_focus", "secondary_focus") else 0
    backbone_count = max(0, big_count - specimen_count)

    if quality_ratio < 0.34:
        grade = "economy"
    elif quality_ratio < 0.72:
        grade = "standard"
    elif quality_ratio < 0.92:
        grade = "boutique"
    else:
        grade = "flagship"
    specimen_grade = _shift_grade(grade, 1) if zone["tier"] == "core_focus" else grade

    ground_cost, ground_items, layer_areas = _estimate_ground_layer_cost(
        zone, grade, catalog, region_factor, custom_prices,
        bare_floor=budget_cny <= minimum + 0.01,
        extreme_economy=quality_ratio < 0.18,
    )
    woody_cost, woody_items = _pick_woody_species_counts(
        zone, specimen_count, backbone_count, small_count, ball_count,
        {
            "specimen_tree": specimen_grade,
            "backbone_tree": grade,
            "accent_small_tree": grade,
            "shrub_ball": grade,
        },
        evergreen_ratio, site_palette, catalog, region_factor, custom_prices,
    )
    soil_direct = float(bounds["soil_direct_cny"])
    irrigation_direct = float(bounds["irrigation_direct_cny"])
    fees = compute_fee_breakdown(soil_direct, ground_cost + woody_cost, irrigation_direct, fee_cfg)

    # If the allocated budget is between floors, lower optional woody quantities first.
    while fees["grand_total_cny"] > budget_cny + 0.01 and tree_count > int(bounds["min_trees"]):
        tree_count -= 1
        small_count = int(round(tree_count * small_share))
        big_count = max(0, tree_count - small_count)
        specimen_count = int(round(big_count * min(0.45, spec_share))) if zone["tier"] in ("core_focus", "secondary_focus") else 0
        backbone_count = max(0, big_count - specimen_count)
        woody_cost, woody_items = _pick_woody_species_counts(
            zone, specimen_count, backbone_count, small_count, ball_count,
            {"specimen_tree": specimen_grade, "backbone_tree": grade, "accent_small_tree": grade, "shrub_ball": grade},
            evergreen_ratio, site_palette, catalog, region_factor, custom_prices,
        )
        fees = compute_fee_breakdown(soil_direct, ground_cost + woody_cost, irrigation_direct, fee_cfg)

    total = fees["grand_total_cny"]
    return {
        "ground_items": ground_items,
        "woody_items": woody_items,
        "layer_areas_m2": {key: _round2(value) for key, value in layer_areas.items()},
        "grade": grade,
        "tree_count": tree_count,
        "tree_count_min": int(bounds["min_trees"]),
        "tree_count_target": int(bounds["target_trees"]),
        "tree_count_max": int(bounds["max_trees"]),
        "shrub_ball_count": ball_count,
        "fees": fees,
        "recommended_total_cny": total,
        "allocated_budget_cny": _round2(budget_cny),
        "budget_headroom_cny": _round2(budget_cny - total),
        "budget_fit": total <= budget_cny + 0.01,
        "minimum_compliance": budget_cny >= minimum - 0.01,
        "standard_reached": total >= standard - 0.01,
    }


def estimate_project(
    *,
    total_area_m2: float | None = None,
    total_budget_cny: float | None = None,
    budget_per_m2_cny: float | None = None,
    zones: list[dict[str, Any]] | None = None,
    project_type: str = "residential_community",
    region: str | None = None,
    region_factor: float | None = None,
    pricing_mode: str = "standard_zhejiang",
    soil_condition: str = "normal",
    irrigation: str = "none",
    focus_area_ratio: float | None = None,
    brief_path: str | Path | None = None,
    evergreen_ratio: float = 0.55,
    custom_prices: dict[str, Any] | None = None,
    fee_overrides: dict[str, float] | None = None,
    catalog_path: str | Path | None = None,
) -> dict[str, Any]:
    """Estimate landscape cost and planting capacity for a complete project.

    This is an estimate/decision aid, not a tender price. Project information prices,
    approved planting schedules and contract measurement rules must override the catalog.
    """
    catalog = load_cost_catalog(catalog_path)
    if total_budget_cny is not None and budget_per_m2_cny is not None:
        raise ValueError("total_budget_cny 与 budget_per_m2_cny 只能提供一个")
    if budget_per_m2_cny is not None:
        if total_area_m2 is None and not zones and not brief_path:
            raise ValueError("使用 budget_per_m2_cny 时必须同时提供 total_area_m2、zones 或 brief_path")
    if evergreen_ratio < 0 or evergreen_ratio > 1:
        raise ValueError("evergreen_ratio 必须在 [0, 1] 之间")

    normalized_zones, resolved_area, project_spec = resolve_zones(
        total_area_m2=total_area_m2, zones=zones, project_type=project_type,
        soil_condition=soil_condition, irrigation=irrigation,
        focus_area_ratio=focus_area_ratio, brief_path=brief_path, catalog=catalog,
    )
    if total_budget_cny is None:
        if budget_per_m2_cny is None:
            raise ValueError("必须提供 total_budget_cny 或 budget_per_m2_cny；不允许在缺少预算口径时虚构造价")
        total_budget_cny = float(budget_per_m2_cny) * resolved_area
    total_budget_cny = float(total_budget_cny)
    if not math.isfinite(total_budget_cny) or total_budget_cny < 0:
        raise ValueError("total_budget_cny 必须为非负有限数")

    region_key, region_label, factor = resolve_region_factor(region, region_factor, catalog)
    fee_cfg = resolve_fee_profile(pricing_mode, fee_overrides, catalog)
    palette = _select_site_keystone_palette(project_type)
    bounds = [compute_zone_bounds(z, palette, evergreen_ratio, fee_cfg, factor, custom_prices, catalog) for z in normalized_zones]
    softscape_budget = total_budget_cny
    allocations, allocation_status, shortfall, surplus = allocate_zone_budgets(normalized_zones, bounds, softscape_budget)

    zone_reports: list[dict[str, Any]] = []
    for zone, bnd, allocation in zip(normalized_zones, bounds, allocations):
        plan = _zone_plan_for_budget(zone, allocation, bnd, palette, evergreen_ratio, fee_cfg, factor, custom_prices, catalog)
        zone_reports.append({
            **zone,
            "bounds": bnd,
            "focus": zone["tier"] in ("core_focus", "secondary_focus"),
            "plan": plan,
        })

    recommended_total = _round2(sum(row["plan"]["recommended_total_cny"] for row in zone_reports))
    min_total = _round2(sum(row["bounds"]["minimum_viable_budget_cny"] for row in zone_reports))
    standard_total = _round2(sum(row["bounds"]["standard_reference_budget_cny"] for row in zone_reports))
    max_total = _round2(sum(row["bounds"]["physical_ceiling_budget_cny"] for row in zone_reports))
    tree_min = sum(row["plan"]["tree_count_min"] for row in zone_reports)
    tree_target = sum(row["plan"]["tree_count_target"] for row in zone_reports)
    tree_max = sum(row["plan"]["tree_count_max"] for row in zone_reports)
    tree_recommended = sum(row["plan"]["tree_count"] for row in zone_reports)
    layer_totals: dict[str, float] = defaultdict(float)
    species_totals: Counter[str] = Counter()
    boq_totals: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    fee_totals: dict[str, float] = defaultdict(float)
    for row in zone_reports:
        for key, value in row["plan"]["layer_areas_m2"].items():
            layer_totals[key] += float(value)
        for item in row["plan"]["ground_items"] + row["plan"]["woody_items"]:
            quantity = float(item["quantity"])
            if item["unit"] == "株":
                species_totals[item["species"]] += int(quantity)
            key = (item["category"], item["species"], item["grade"], item["unit"])
            aggregate = boq_totals.setdefault(key, {
                "category": item["category"], "species": item["species"], "grade": item["grade"],
                "unit": item["unit"], "spec": item["spec"], "quantity": 0.0,
                "installed_price": item["installed_price"], "direct_cost_cny": 0.0,
            })
            aggregate["quantity"] += quantity
            aggregate["direct_cost_cny"] += float(item["direct_cost_cny"])
        for key, value in row["plan"]["fees"].items():
            fee_totals[key] += float(value)
    boq = []
    for item in sorted(boq_totals.values(), key=lambda row: (row["category"], row["species"], row["grade"])):
        item["quantity"] = _round2(item["quantity"]) if item["unit"] == "m²" else int(round(item["quantity"]))
        item["direct_cost_cny"] = _round2(item["direct_cost_cny"])
        boq.append(item)

    warnings: list[str] = []
    if allocation_status == "under_minimum_floor":
        warnings.append(f"预算低于全场最低覆绿保底线 {_round2(shortfall):.2f} 元；无法同时满足最低树量与完整覆绿，必须增补预算或调整范围。")
    if total_budget_cny > max_total + 0.01:
        warnings.append(f"预算高于物理配置上限 {_round2(total_budget_cny - max_total):.2f} 元；超出部分不应虚增树量，应转为硬景、管养或预备费。")
    over_allocated = [
        row for row in zone_reports
        if not row["plan"]["budget_fit"]
    ]
    for row in over_allocated:
        over = _round2(row["plan"]["recommended_total_cny"] - row["plan"]["allocated_budget_cny"])
        warnings.append(f"分区 {row['id']} 的最低可行配置仍超分配额 {over:.2f} 元；应增加该区预算、降低配置档次或调整范围。")
    unmatched = [item for row in zone_reports for item in row["plan"]["ground_items"] + row["plan"]["woody_items"] if item.get("price_source") == "estimated_fallback"]
    if unmatched:
        warnings.append(f"有 {len(unmatched)} 项苗木未命中价格库，当前仅为估算；施工图预算必须用项目询价覆盖 custom_prices。")

    return {
        "status": "warning" if warnings else "ok",
        "system": "landscape_cost_system",
        "catalog_version": catalog["meta"].get("version"),
        "measurement_standard": catalog["meta"].get("measurement_standard"),
        "project_type": project_type,
        "project_type_label": project_spec.get("label", project_type),
        "region": {"id": region_key, "label": region_label, "factor": factor},
        "pricing": {"mode": pricing_mode, "label": fee_cfg.get("label"), "fees": fee_cfg},
        "area_m2": resolved_area,
        "budget": {
            "input_total_cny": _round2(total_budget_cny),
            "input_per_m2_cny": _round2(total_budget_cny / resolved_area) if resolved_area else 0.0,
            "allocated_total_cny": _round2(sum(allocations)),
            "recommended_total_cny": recommended_total,
            "minimum_viable_total_cny": min_total,
            "standard_reference_total_cny": standard_total,
            "physical_ceiling_total_cny": max_total,
            "allocation_status": allocation_status,
            "minimum_shortfall_cny": _round2(shortfall),
            "unallocated_surplus_cny": _round2(surplus),
        },
        "capacity": {
            "tree_count_min": tree_min,
            "tree_count_target": tree_target,
            "tree_count_recommended": tree_recommended,
            "tree_count_max": tree_max,
            "ground_layer_area_m2": {key: _round2(value) for key, value in layer_totals.items()},
            "species_quantities": dict(sorted(species_totals.items())),
        },
        "boq": boq,
        "cost_breakdown": {key: _round2(value) for key, value in fee_totals.items()},
        "focus_strategy": {
            "rule": "重点区优先保障最低骨架与品质树种，剩余预算按面积×重点权重加权分配；不得用重点区超配掩盖普通区低于最低覆绿线。",
            "focus_zone_ids": [row["id"] for row in zone_reports if row["focus"]],
        },
        "zones": zone_reports,
        "warnings": warnings,
        "assumptions": [
            "价格为估算基准，不替代项目询价、信息价、招标控制价或结算审核。",
            "树量按每100m²密度上下限与场景修正估算，最终必须回到苗木表、树位、冠幅、消防和管线复核。",
            "绿地面积、树种规格、土壤与灌溉条件缺失时，结果只能作为方案阶段容量分析。",
        ],
    }


def reconcile_planting_takeoff(estimate, rows, *, catalog_path=None, custom_prices=None):
    """Reprice a measured, mutually exclusive ground cover and individually placed woody plants."""
    catalog = load_cost_catalog(catalog_path)
    zones = {zone['id']: zone for zone in estimate['zones']}
    quantities = defaultdict(float)
    identifiers = set()
    for row in rows:
        identity = (row['zone'], row['id'])
        quantity = float(row['quantity'])
        if row['zone'] not in zones or not row['id'] or identity in identifiers:
            raise ValueError(f'无效分区或重复计量对象：{identity}')
        if not math.isfinite(quantity) or quantity <= 0 or row['unit'] not in ('株', 'm²'):
            raise ValueError(f'工程量或单位错误：{identity}')
        if row['unit'] == '株' and quantity != 1:
            raise ValueError(f'点状乔灌须逐株登记：{identity}')
        if row['grade'] not in GRADE_ORDER:
            raise ValueError(f'未知计价等级：{row["grade"]}')
        identifiers.add(identity)
        key = (row['zone'], row['code'], row['species'], row['grade'], row['unit'])
        quantities[key] += quantity
    items, summaries, warnings = [], [], []
    for (zone, code, species, grade, unit), quantity in sorted(quantities.items()):
        rate = resolve_species_price(species, grade, catalog, estimate['region']['factor'], custom_prices)
        if not rate['matched']:
            raise ValueError(f'缺少已核品种单价：{species}')
        category = rate['category']
        if (category in (*TREE_CATEGORIES, 'shrub_ball')) != (unit == '株'):
            raise ValueError(f'图例与计价单位不一致：{code} {species} {unit}')
        items.append(dict(zone=zone, code=code, species=species, grade=rate['grade'], category=category,
                          unit=unit, quantity=quantity, installed_price=rate['installed_price'],
                          source=rate['price_source'], direct_cost_cny=_round2(quantity * rate['installed_price'])))
    for key, zone in zones.items():
        local = [row for row in items if row['zone'] == key]
        area = sum(row['quantity'] for row in local if row['unit'] == 'm²')
        if abs(area - zone['area_m2']) > .015:
            raise ValueError(f'{key} 地面实排面积不闭合：{area:.3f} / {zone["area_m2"]:.3f} m²')
        trees = int(sum(row['quantity'] for row in local if row['category'] in TREE_CATEGORIES))
        balls = int(sum(row['quantity'] for row in local if row['category'] == 'shrub_ball'))
        bounds = zone['bounds']
        if not bounds['min_trees'] <= trees <= bounds['max_trees']:
            warnings.append(f"{key} 区实排 {trees} 株，超出模型参考区间 {bounds['min_trees']}–{bounds['max_trees']} 株，复核场地限制与分区类型")
        summaries.append(dict(zone=key, area_m2=area, trees=trees, balls=balls,
                              reference_min=bounds['min_trees'], reference_max=bounds['max_trees'],
                              planting_cny=_round2(sum(row['direct_cost_cny'] for row in local))))
    fees = compute_fee_breakdown(sum(row['bounds']['soil_direct_cny'] for row in zones.values()),
                                 sum(row['planting_cny'] for row in summaries),
                                 sum(row['bounds']['irrigation_direct_cny'] for row in zones.values()),
                                 estimate['pricing']['fees'])
    if fees['grand_total_cny'] > estimate['budget']['input_total_cny']:
        warnings.append('实排估算高于输入预算，请按已核工程量复核档次和范围')
    return dict(status='review' if warnings else 'ok', zones=summaries, items=items, cost_breakdown=fees,
                scenario_cny=estimate['budget']['input_total_cny'], warnings=warnings)


def estimate_from_json(payload: dict[str, Any], *, catalog_path: str | Path | None = None) -> dict[str, Any]:
    """JSON-friendly wrapper used by CLI/MCP and external skill callers."""
    if not isinstance(payload, dict):
        raise ValueError("造价输入必须是 JSON object")
    args = dict(payload)
    args.pop("catalog_path", None)
    return estimate_project(catalog_path=catalog_path, **args)

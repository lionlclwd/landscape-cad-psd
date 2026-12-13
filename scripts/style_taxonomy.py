"""Resolve source-backed landscape styles and validate their scale-specific CASE mappings."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = SKILL_ROOT.parent
TAXONOMY_PATH = SKILL_ROOT / "references" / "style-taxonomy.json"
PROFILES_PATH = SKILL_ROOT / "references" / "style-profiles.json"


def load_taxonomy(path: Path = TAXONOMY_PATH) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def list_families(path: Path = TAXONOMY_PATH) -> list[dict]:
    return list(load_taxonomy(path).get("families", []))


def resolve_family(style_or_family_id: str, path: Path = TAXONOMY_PATH) -> dict | None:
    key = (style_or_family_id or "").strip()
    return next((row for row in list_families(path) if key in (row["id"], row["name"])), None)


def resolve_profile_id(style_or_family: str, path: Path = TAXONOMY_PATH) -> str | None:
    family = resolve_family(style_or_family, path)
    return family["representative_profile"] if family else None


def resolve_specimen_pack(profile_id: str, path: Path = TAXONOMY_PATH) -> dict | None:
    """No generated specimen packs are part of the source-backed style index."""
    return None


def build_crown_selection(profile_id: str, path: Path = TAXONOMY_PATH) -> dict | None:
    """Crown selections come from style_asset_cases.select_case at a print scale."""
    return None


def verify_taxonomy(path: Path = TAXONOMY_PATH) -> dict:
    data = load_taxonomy(path)
    profiles = json.loads(PROFILES_PATH.read_text(encoding="utf-8"))["profiles"]
    profile_ids = {row["id"] for row in profiles}
    families = data.get("families", [])
    indexed = {row["id"] for row in families}
    if indexed != profile_ids:
        raise ValueError(f"Source style coverage mismatch: missing={sorted(profile_ids-indexed)}, extra={sorted(indexed-profile_ids)}")

    rules = json.loads((SKILL_ROOT / "references/style-asset-cases.json").read_text(encoding="utf-8"))
    index = json.loads((SKILL_ROOT / "assets/plan-library/cases/index.json").read_text(encoding="utf-8"))
    checked_cases = 0
    verified = {}
    for style in families:
        rows = style.get("source_cases_by_scale", [])
        if len(rows) != len(rules["scales"]):
            raise ValueError(f"Missing scale coverage for {style['id']}")
        key=rules['profiles'][style['id']]
        sheet, column=key.split('/')
        choice={'native':'native','psd':'reference'}.get(sheet,column)
        for scale in rules['scales']:
            row = next((item for item in rows if item["scale"] == scale), None)
            if row is None or row.get('source_id')!=key or row.get("case") != choice:
                raise ValueError(f"Style scale mapping differs for {style['id']} at {scale}")
            if choice=='native':
                continue
            source = (json.loads((PROFILES_PATH.parent/'modern-park-preset.json').read_text('utf8'))
                      if choice=='reference' else index['cases'][key])
            source_path = WORKSPACE_ROOT / source["source"]
            if source_path not in verified:
                with source_path.open("rb") as handle:
                    verified[source_path] = hashlib.file_digest(handle, "sha256").hexdigest()
            if (row.get("source_file") != source["source"] or
                    row.get("source_sha256") != source["source_sha256"] or
                    verified[source_path] != source["source_sha256"]):
                raise ValueError(f"Source fingerprint differs for {style['id']} at {scale}/{choice}")
            checked_cases += 1

    return {"styles": len(families), "profile_coverage": len(indexed),
            "supported_styles": sum(style["supported"] for style in families),
            "source_cases": checked_cases}


if __name__ == "__main__":
    print(json.dumps(verify_taxonomy(), ensure_ascii=False, indent=2))

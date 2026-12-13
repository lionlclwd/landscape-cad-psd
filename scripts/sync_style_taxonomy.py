"""Regenerate the landscape style index from the provided material boards and PSD catalog."""
import json

from catalog_style_references import OUTPUT, build
from style_asset_cases import RULES, SKILL


def main():
    build()
    references = json.loads(OUTPUT.read_text("utf8"))
    profiles_path = RULES.with_name("style-profiles.json")
    profiles_doc = json.loads(profiles_path.read_text("utf8"))
    profile_ids = {profile["id"] for profile in profiles_doc["profiles"]}
    if profile_ids != {style["id"] for style in references["style_sets"]}:
        raise ValueError("Style profiles and source-board records do not match")

    styles = []
    for record in references["style_sets"]:
        styles.append({
            "id": record["id"],
            "name": record["name"],
            "representative_profile": record["id"],
            "member_profiles": [record["id"]],
            "supported": all(row.get("case") for row in record["source_cases_by_scale"]),
            "source_cases_by_scale": record["source_cases_by_scale"],
        })
    taxonomy = {
        "version": references["version"],
        "as_of": "2026-12-12",
        "description": "Style entries resolve to original SCALE CASE columns and their registered PSD layers.",
        "source_basis": references["source_basis"],
        "source_sheets": references["source_sheets"],
        "families": styles,
        "published_project_reference_ids": [row["id"] for row in references["published_projects"]],
    }
    taxonomy_path = SKILL / "references/style-taxonomy.json"
    taxonomy_path.write_text(json.dumps(taxonomy, ensure_ascii=False, indent=2) + "\n", "utf8")

    profiles_doc.pop("style_families", None)
    for profile in profiles_doc["profiles"]:
        profile.pop("style_family", None)
    profiles_path.write_text(json.dumps(profiles_doc, ensure_ascii=False, indent=2) + "\n", "utf8")
    print(json.dumps({"source_styles": len(styles),
                      "supported_styles": sum(style["supported"] for style in styles),
                      "source_sheets": len(references["source_sheets"]),
                      "published_plan_precedents": len(references["published_projects"]),
                      "taxonomy": str(taxonomy_path)}, ensure_ascii=False))


if __name__ == "__main__":
    main()

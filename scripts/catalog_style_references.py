"""Build an auditable catalog of the supplied material sheets and published plan precedents."""
import hashlib
import json
from pathlib import Path

from style_asset_cases import INDEX, RULES, SKILL, load


ROOT = SKILL.parent
PUBLISHED = ROOT / "分析成果/成品彩平风格依据/研究/published-sources.json"
OUTPUT = SKILL / "references/style-reference-catalog.json"

FIGURE_NOTES = {
    "SWA-baoan-1": "大面积滨水蓝灰与连续绿地并置，园路和岸线以细线划分，整体结构适合观察公园总图的水陆层次。",
    "SASAKI-riverwalk-1": "狭长滨河场地以分段功能标注、蓝色水面和灰色城市底图组织阅读。",
    "SASAKI-riverwalk-2": "小范围滨河节点以较密集的铺装线、设施和岸线边缘表现硬质空间。",
    "SASAKI-lawn-1": "绿地被压缩为明确的草坪块面，周围建筑和道路保留浅灰工程底图。",
    "WTD-sanya-1": "大图以浅灰建筑和铺装承托少量绿地与园路，整体图面明度较高。",
    "SPI-song-1": "建筑、庭院与园路以浅底色和清晰边界呈现，植栽保持在建筑空间之间。",
    "SPI-jiuqu-1": "住宅组团之间的绿地、水面和园路具有清楚的色彩分区，图上保留了建筑轮廓。",
    "LA-zhongjiang-1": "小尺度生态园以低对比底图衬托树木、活动空间和水面。",
    "LA-zhongjiang-2": "长条形公园总图使用连续绿色带状空间连接多个节点，整体图例和道路边界易读。",
}


def digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def build():
    rules = load(RULES)
    index = load(INDEX)
    profiles = json.loads((RULES.with_name("style-profiles.json")).read_text("utf8"))["profiles"]
    verified = json.loads(PUBLISHED.read_text("utf8"))
    projects = []
    for article in verified["articles"]:
        for figure in article.get("figures", []):
            figure_id = Path(figure["figure_file"]).stem
            if figure_id not in FIGURE_NOTES or Path(figure["figure_file"]).suffix.lower() == ".gif":
                continue
            image = ROOT / figure["figure_file"]
            if digest(image) != figure["figure_sha256"]:
                raise ValueError(f"Published image hash mismatch: {figure_id}")
            projects.append({
                "id": figure_id,
                "project": article["title"],
                "caption": figure["caption"],
                "studio": next((studio for studio in ("SWA Group", "Sasaki", "WTD纬图设计", "山水比德", "奥雅股份")
                                 if studio.casefold() in article["title"].casefold()), ""),
                "article_url": article["article_url"],
                "image_file": figure["figure_file"].replace("\\", "/"),
                "image_sha256": figure["figure_sha256"],
                "dimensions_px": figure["dimensions_px"],
                "observed_features": FIGURE_NOTES[figure_id],
                "use": "用于对照已发表彩平的图面层级与视觉处理；本图不作为本地素材库的材质或树冠来源。",
            })

    style_sets = []
    for profile in profiles:
        profile_id = profile["id"]
        key=rules['profiles'][profile_id]
        source_sheet,case_id=key.split('/')
        case_rows = []
        for sheet in rules["scales"]:
            if source_sheet=='native':
                case_rows.append(dict(scale=sheet,case='native',source_id=key,name=profile['name']))
                continue
            if source_sheet=='psd':
                park=load(RULES.with_name(profile['catalog']))
                case_rows.append(dict(scale=sheet,case='reference',source_id=key,name=profile['name'],
                                      source_file=park['source'],source_sha256=park['source_sha256'],
                                      single_crowns=[asset for asset,meta in park['plants'].items() if meta['role']=='crown'],
                                      surface_samples=list(park['materials'])))
                continue
            entry = index["cases"][key]
            case_rows.append({
                "scale": sheet,
                "source_id": key,
                "source_scale": source_sheet,
                "case": case_id,
                "name": entry["name"],
                "source_file": entry["source"],
                "source_sha256": entry["source_sha256"],
                "preview_file": entry["preview"],
                "roles": list(entry["roles"]),
                "single_crowns": [row["id"] for row in load(SKILL / "assets/plan-library/catalog.json")["trees"]
                                  if row.get("case") == key],
                "surface_samples": [role["tile"] for role in entry["roles"].values() if role.get("tile")],
            })
        style_sets.append({
            "id": profile_id,
            "name": profile["name"],
            "observed_direction": profile.get("visual_direction", ""),
            "source_cases_by_scale": case_rows,
        })

    boards = load(INDEX)["cases"]
    source_sheets = {}
    for record in boards.values():
        source = record["source"]
        source_path = ROOT / source
        source_sheets[source] = digest(source_path)

    result = {
        "version": "2.0.0",
        "source_basis": "四图原板 11 列、原夜景、现代公园独立 PSD。",
        "selection_rule": "一列一套，出图比例不改变素材出处。现代公园与夜景单独调用。",
        "source_sheets": source_sheets,
        "style_sets": style_sets,
        "published_projects": projects,
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf8")
    print(json.dumps({"style_sets": len(style_sets), "source_sheets": len(source_sheets),
                      "published_plans": len(projects), "output": str(OUTPUT)}, ensure_ascii=False))


if __name__ == "__main__":
    build()

"""Catalog texture files and create contact sheets, preserving source pixels and scale provenance."""
import argparse
import collections
import hashlib
import html
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from _io_utils import configure_utf8_stdio

PRESERVED_AUDIT_FIELDS = (
    "seam_grade",
    "avoid_for_large_fill",
    "visual_caution",
    "recommended_roles",
    "visual_audited",
    "stone",
    "seam_status",
)


def compute_illumination_gradient(array: np.ndarray) -> float:
    """Estimate top-bottom and left-right mean brightness drift (0..255) that causes tiling seams."""
    h, w = array.shape[:2]
    band_h = max(1, h // 5)
    band_w = max(1, w // 5)
    luma = 0.299 * array[:, :, 0] + 0.587 * array[:, :, 1] + 0.114 * array[:, :, 2]
    v_grad = abs(float(luma[:band_h, :].mean()) - float(luma[-band_h:, :].mean()))
    h_grad = abs(float(luma[:, :band_w].mean()) - float(luma[:, -band_w:].mean()))
    return round(max(v_grad, h_grad), 2)


def classify_seam_grade(edge_diff: dict, gradient_diff: float) -> tuple[str, bool]:
    """Assign an automatic seam screening tier without overriding manual visual audits."""
    max_edge = max(float(edge_diff["left_right"]), float(edge_diff["top_bottom"]))
    if gradient_diff >= 35.0:
        return "high_gradient_caution", True
    if max_edge <= 12.0:
        return "low_edge_diff_candidate", False
    if max_edge <= 24.0:
        return "moderate_edge_diff_review", False
    return "high_edge_diff_review", False


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    existing_audits = {}
    existing_catalog = args.output / "materials.json"
    prior = {}
    if existing_catalog.is_file():
        try:
            prior = json.loads(existing_catalog.read_text(encoding="utf-8"))
            for item in prior.get("materials", []):
                if item.get("visual_audited") and item.get("sha256"):
                    existing_audits[item["sha256"]] = {
                        k: item[k] for k in PRESERVED_AUDIT_FIELDS if k in item
                    }
        except (OSError, json.JSONDecodeError):
            pass
    thumbs = args.output / "thumbs"
    thumbs.mkdir(exist_ok=True)
    records = []
    hashes = {}
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 13)
    sheets = []
    for index, source in enumerate(sorted(p for p in args.source.rglob("*") if p.is_file())):
        asset_id = f"MAT-{index + 1:04d}"
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        record = {"id": asset_id, "asset_key": "sha256:" + digest, "path": str(source.resolve()), "relative_path": source.relative_to(args.source).as_posix(), "category": source.parent.name, "sha256": digest, "file_bytes": source.stat().st_size, "duplicate_of": hashes.get(digest), "world_repeat_mm": None, "physical_properties": "requires material specification", "seam_status": "requires tiled visual review"}
        hashes.setdefault(digest, asset_id)
        try:
            if source.suffix.lower() in (".psd", ".psb"):
                from psd_tools import PSDImage
                psd = PSDImage.open(source)
                image = psd.topil()
            else:
                image = Image.open(source)
                image = ImageOps.exif_transpose(image)
            record["width"], record["height"] = image.size
            record["mode"] = image.mode
            record["icc_present"] = bool(image.info.get("icc_profile"))
            rgba = image.convert("RGBA")
            record["alpha_range"] = list(rgba.getchannel("A").getextrema())
            flat = Image.new("RGB", rgba.size, "white")
            flat.paste(rgba, mask=rgba.getchannel("A"))
            # Edge values flag possible discontinuities. They do not certify seamless tiling.
            edge = flat.copy()
            edge.thumbnail((512, 512))
            array = np.asarray(edge, dtype=np.float32)
            record["edge_difference_0_255"] = {"left_right": round(float(np.abs(array[:, 0] - array[:, -1]).mean()), 3), "top_bottom": round(float(np.abs(array[0] - array[-1]).mean()), 3)}
            record["mean_rgb_display"] = [round(float(v), 2) for v in array.mean(axis=(0, 1))]
            grad = compute_illumination_gradient(array)
            seam_grade, avoid_fill = classify_seam_grade(record["edge_difference_0_255"], grad)
            record["illumination_gradient_diff"] = grad
            record["seam_grade"] = seam_grade
            record["avoid_for_large_fill"] = avoid_fill
            record["recommended_roles"] = []
            record["visual_audited"] = False
            if digest in existing_audits:
                record.update(existing_audits[digest])
            preview = flat.copy()
            preview.thumbnail((240, 180))
            preview.save(thumbs / (asset_id + ".jpg"), quality=88)
            record["thumbnail"] = "thumbs/" + asset_id + ".jpg"
            sheets.append((preview, record))
            image.close(); rgba.close(); flat.close(); edge.close()
        except (OSError, ValueError, NotImplementedError) as error:
            record["error"] = str(error)[:300]
        records.append(record)
    sheet_paths = []
    pages = [(f'materials-{start // 40 + 1:02d}.jpg', sheets[start:start + 40]) for start in range(0, len(sheets), 40)]
    stone_sheets = [pair for pair in sheets if 'stone' in pair[1]]
    for start in range(0, len(stone_sheets), 40):
        pages.append((f'stone-{start // 40 + 1:02d}.jpg', stone_sheets[start:start + 40]))
    for filename, batch in pages:
        sheet = Image.new("RGB", (1500, ((len(batch) + 4) // 5) * 235), "#eeeeee")
        draw = ImageDraw.Draw(sheet)
        for i, (preview, record) in enumerate(batch):
            x, y = i % 5 * 300, i // 5 * 235
            sheet.paste(preview, (x + 8, y + 5))
            draw.text((x + 8, y + 187), record["id"] + " " + record["category"], font=font, fill="black")
            draw.text((x + 8, y + 207), Path(record["path"]).name[:30], font=font, fill="black")
        sheet.save(args.output / filename, quality=90)
        sheet_paths.append(filename)
        sheet.close()
    for preview, _ in sheets:
        preview.close()
    summary = {"files": len(records), "unique_hashes": len(hashes), "duplicates": sum(bool(r["duplicate_of"]) for r in records), "readable": sum("error" not in r for r in records), "categories": dict(collections.Counter(r["category"] for r in records)), "world_scale_status": "all require supplied real dimensions or project calibration"}
    summary.update(visual_audited_count=sum(bool(row.get('visual_audited')) for row in records),
                   high_gradient_flagged_count=sum(bool(row.get('avoid_for_large_fill')) for row in records),
                   stone_count=sum('stone' in row for row in records))
    if prior.get('summary', {}).get('audit_updated_at'):
        summary['audit_updated_at'] = prior['summary']['audit_updated_at']
    (args.output / "materials.json").write_text(json.dumps({"summary": summary, "materials": records}, ensure_ascii=False, indent=2), encoding="utf-8")
    cards = []
    for r in sorted(records, key=lambda row: 'stone' not in row):
        if "thumbnail" in r:
            text = html.escape(r["id"] + " · " + r["category"] + " · " + Path(r["path"]).name)
            if 'stone' in r:
                stone = r['stone']
                kind = '含板缝 · 仅图案参考' if stone['joints'] else '纯石纹 · 另排板缝'
                text += '<br>' + kind + ' · ' + html.escape(' / '.join(stone['keywords']))
                text += '<br><a href="{}">{}</a> · CC0'.format(html.escape(stone['original']), html.escape(stone['provider']))
            cards.append(f'<figure><img loading="lazy" src="{r["thumbnail"]}"><figcaption>{text}<br>{r["width"]} × {r["height"]} px</figcaption></figure>')
    document = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>铺装与景观材质索引</title><style>body{font-family:"Microsoft YaHei",sans-serif;margin:28px;background:#f5f4f0;color:#222}main{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px}figure{margin:0;background:white;padding:12px}img{max-width:100%;height:180px;object-fit:contain}figcaption{font-size:13px;overflow-wrap:anywhere}p{max-width:1000px}</style><h1>铺装与景观材质索引</h1><p>目录包含源文件类别、像素尺寸与去重记录。真实模数、防滑、透水和承载性能需要材料规格或工程资料。边缘色差用于提示接缝复核。</p><main>' + ''.join(cards) + '</main></html>'
    (args.output / "index.html").write_text(document, encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()

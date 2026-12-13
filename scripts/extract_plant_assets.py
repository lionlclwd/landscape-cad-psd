"""Export separated RGBA motifs from the two reviewed source sheets, and verify reconstruction."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from psd_tools import PSDImage

from _io_utils import configure_utf8_stdio

PRESERVED_PLANT_FIELDS = (
    "visual_style",
    "single_tree_usable",
    "is_stylized_line_overlay",
    "visual_notes",
    "visual_audited_at",
)


def components(mask):
    height, width = mask.shape
    labels = np.zeros(mask.shape, dtype=np.int32)
    count = 0
    sizes = {}
    for y, x in zip(*np.where(mask)):
        if labels[y, x]:
            continue
        count += 1
        labels[y, x] = count
        stack = [(int(x), int(y))]
        size = 0
        while stack:
            xx, yy = stack.pop()
            size += 1
            for nx, ny in ((xx-1, yy), (xx+1, yy), (xx, yy-1), (xx, yy+1)):
                if 0 <= nx < width and 0 <= ny < height and mask[ny, nx] and not labels[ny, nx]:
                    labels[ny, nx] = count
                    stack.append((nx, ny))
        sizes[count] = size
    return labels, sizes


def extract(inventory, output):
    data = json.loads(inventory.read_text(encoding="utf-8"))
    digest = data["source_sha256"]
    if digest[:10] not in ("841963b1a1", "10ec8c2a63"):
        raise ValueError("This segmentation recipe is visually reviewed only for the two supplied plant sheets.")
    source = Path(data["source"])
    with source.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == digest
    psd = PSDImage.open(source)
    raw = psd[0].topil().convert("RGBA")
    rgba = np.array(raw)
    alpha = rgba[:, :, 3]
    step = 4
    padded = np.pad(alpha, ((0, (-alpha.shape[0]) % step), (0, (-alpha.shape[1]) % step)))
    pooled = padded.reshape(padded.shape[0]//step, step, padded.shape[1]//step, step).max(axis=(1, 3))
    # Dilation is used ONLY to associate pixels; exported alpha is never dilated.
    mask = np.array(Image.fromarray(pooled).point(lambda a: 255 if a else 0).filter(ImageFilter.MaxFilter(3))) > 0
    labels, sizes = components(mask)
    major = [k for k, n in sizes.items() if n >= 100]
    for k, n in sizes.items():
        if n >= 100:
            continue
        small = np.column_stack(np.where(labels == k)).mean(axis=0)
        # Review of the first sheet identifies the tiny detached pixels below its central canopy.
        if digest.startswith("841963b1a1") and 800/step < small[1] < 860/step and 1080/step < small[0] < 1130/step:
            target = int(labels[800//step, 840//step])
            assert target in major
        else:
            raise ValueError(f"Unreviewed detached component {k}: {small.tolist()}")
        labels[labels == k] = target
    full_labels = labels.repeat(step, 0).repeat(step, 1)[:raw.height, :raw.width]
    rebuilt = np.zeros_like(rgba)
    records = []
    for k in major:
        included = (full_labels == k) & (alpha > 0)
        yy, xx = np.where(included)
        box = [int(xx.min()), int(yy.min()), int(xx.max()+1), int(yy.max()+1)]
        x0, y0, x1, y1 = box
        pixels = rgba[y0:y1, x0:x1].copy()
        active = included[y0:y1, x0:x1]
        pixels[~active] = 0
        ident = "PLANT-" + hashlib.sha256((digest + ":L0:" + str(box)).encode()).hexdigest()[:16]
        png = output / (ident + ".png")
        Image.fromarray(pixels).save(png)
        # Round-trip the actual saved PNG, rather than the in-memory crop.
        saved = np.asarray(Image.open(png))
        target = rebuilt[y0:y1, x0:x1]
        assert not np.any((target[:, :, 3] > 0) & active)
        target[active] = saved[active]
        opaque_mask = saved[:, :, 3] > 16
        if np.any(opaque_mask):
            med_rgb = np.median(saved[:, :, :3][opaque_mask], axis=0)
            median_hex = "".join(f"{int(np.clip(round(float(v)), 0, 255)):02X}" for v in med_rgb)
            opaque_mean_alpha = round(float(saved[:, :, 3][opaque_mask].mean()) / 255.0, 3)
        else:
            median_hex = "000000"
            opaque_mean_alpha = 0.0
        png_digest = hashlib.sha256(png.read_bytes()).hexdigest()
        records.append({"id": ident, "file": png.name, "source": str(source), "source_sha256": digest,
                        "layer_index": 0, "bbox_px": box, "size_px": [x1-x0, y1-y0],
                        "anchor_px": [(x1-x0)/2, (y1-y0)/2], "anchor_basis": "visual bounding-box center, not surveyed trunk",
                        "physical_crown_m": None, "species": None, "species_evidence": None,
                        "motif_type": "canopy or plant group; identify visually before placement",
                        "png_sha256": png_digest,
                        "median_rgb_hex": median_hex,
                        "opaque_mean_alpha": opaque_mean_alpha})
    visible = alpha > 0
    alpha_mismatch = int(np.count_nonzero(rebuilt[:, :, 3] != alpha))
    visible_rgb_mismatch = int(np.count_nonzero(np.any(rebuilt[:, :, :3] != rgba[:, :, :3], axis=2) & visible))
    assert alpha_mismatch == 0 and visible_rgb_mismatch == 0
    return records, {"source_sha256": digest, "assets": len(records), "alpha_mismatch_pixels": alpha_mismatch,
                     "visible_rgb_mismatch_pixels": visible_rgb_mismatch, "method": "lossless saved-PNG reconstruction"}


def main():
    configure_utf8_stdio()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("analysis", type=Path)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=True)
    existing_audits = {}
    existing_index = a.output / "assets.json"
    if existing_index.is_file():
        try:
            prior = json.loads(existing_index.read_text(encoding="utf-8"))
            for item in prior.get("assets", []):
                if item.get("png_sha256") and any(k in item for k in PRESERVED_PLANT_FIELDS):
                    existing_audits[item["png_sha256"]] = {
                        k: item[k] for k in PRESERVED_PLANT_FIELDS if k in item
                    }
        except (OSError, json.JSONDecodeError):
            pass
    assets, proofs = [], []
    for inv in sorted(a.analysis.glob("*ID_120*/inventory.json")):
        records, proof = extract(inv, a.output)
        assets += records
        proofs.append(proof)
    if len(proofs) != 2:
        raise ValueError("Expected the two reviewed source sheets")
    for rec in assets:
        if rec["png_sha256"] in existing_audits:
            rec.update(existing_audits[rec["png_sha256"]])
    index = {"assets": assets, "verification": proofs,
             "limitations": "Plant species and real size unknown. First sheet includes a combined overlapping plant motif; do not split it into presumed trees."}
    (a.output / "assets.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 12)
    sheet = Image.new("RGB", (1500, ((len(assets)+4)//5)*270), "#eeeeee")
    draw = ImageDraw.Draw(sheet)
    for i, r in enumerate(assets):
        im = Image.open(a.output / r["file"])
        im.thumbnail((270, 220))
        x, y = i % 5 * 300, i // 5 * 270
        sheet.paste(im, (x+10, y+5), im.getchannel("A"))
        draw.text((x+8, y+230), r["id"], font=font, fill="black")
        draw.text((x+8, y+249), str(r["size_px"])+" px / 实际冠幅待定", font=font, fill="black")
    sheet.save(a.output / "asset-sheet.jpg", quality=92)
    print(json.dumps({"assets": len(assets), "verification": proofs}, ensure_ascii=False))


if __name__ == "__main__":
    main()

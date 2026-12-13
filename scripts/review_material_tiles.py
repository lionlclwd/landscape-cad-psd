"""Generate 2 by 2 repeat proofs for explicitly selected material IDs; no scale or seam correction."""
import argparse
import json
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps

from _io_utils import configure_utf8_stdio


def main():
    configure_utf8_stdio()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalog", type=Path)
    p.add_argument("--ids", nargs="+", required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=True)
    lookup = {r["id"]: r for r in json.loads(a.catalog.read_text(encoding="utf-8"))["materials"]}
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 17)
    reports = []
    for ident in a.ids:
        r = lookup[ident]
        source = ImageOps.exif_transpose(Image.open(r["path"]))
        if source.mode not in ("RGB", "RGBA"):
            source = source.convert("RGBA")
        source.thumbnail((420, 420))
        w, h = source.size
        tile = Image.new("RGB", (w*2, h*2), "white")
        for y in range(2):
            for x in range(2):
                tile.paste(source, (x*w, y*h), source.getchannel("A") if "A" in source.getbands() else None)
        panel = Image.new("RGB", (900, 960), "#f4f3ef")
        panel.paste(tile, ((900-tile.width)//2, 65))
        draw = ImageDraw.Draw(panel)
        draw.text((20, 15), ident + " · 2 × 2 重复预览", font=font, fill="black")
        draw.text((20, 905), "未修缝，保持源图比例；实际铺装尺寸待材料规格标定。", font=font, fill="black")
        panel.save(a.output / (ident + "-repeat.jpg"), quality=94)
        reports.append({"id": ident, "asset_key": "sha256:"+r["sha256"], "preview": ident+"-repeat.jpg",
                        "source": r["path"], "repeat_grid": [2, 2], "physical_repeat_mm": None,
                        "review_status": "visual review required; no automatic seamless certification"})
    (a.output/"repeat-proofs.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    for start in range(0,len(reports),4):
        sheet=Image.new("RGB",(1200,1280),"white")
        for n,r in enumerate(reports[start:start+4]):
            im=Image.open(a.output/r["preview"]); im.thumbnail((600,640))
            sheet.paste(im,(n%2*600,n//2*640))
        sheet.save(a.output/f"repeat-sheet-{start//4+1:02d}.jpg",quality=92)
    print(json.dumps({"repeat_proofs": len(reports)}))


if __name__ == "__main__":
    main()

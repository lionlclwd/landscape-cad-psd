"""Lay out the bundled legend assets above their corresponding colored-plan samples."""

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "assets/plan-library"
DETAILS = ROOT / "assets/style-previews/details"
LEGEND_ROWS = ("TREE", "SHRUB", "LAWN", "STRUCTURE", "WALL", "WATER", "VEHICLE", "UMBRELLA")
CASE_TITLES = ("CASE ONE", "CASE TWO", "CASE THREE")
ROW_HEIGHT = 92
SAMPLE_TOP = 84 + len(LEGEND_ROWS) * ROW_HEIGHT


def read_json(path):
    return json.loads(path.read_text("utf-8"))


def legend_items(style, case, inventory):
    materials = inventory["materials"]
    roles = case.get("roles", {})
    rows = {}
    if roles:
        for label in ("SHRUB", "LAWN", "WATER"):
            role = roles.get(label, {})
            if tile := role.get("tile"):
                rows[label] = [BUNDLE / materials[tile]["file"]]
        if "STRUCTURE" not in roles:
            paving = [roles[role]["tile"] for role in ("PAVE-general", "PAVE-feature") if role in roles]
            if paving:
                rows["PAVING"] = [BUNDLE / materials[key]["file"] for key in paving]
        for role in ("STRUCTURE", "WALL", "VEHICLE", "UMBRELLA"):
            if role in roles:
                rows[role] = [DETAILS / f"{style['id']}-{role.lower()}.webp"]
    else:
        choices = style["material_roles"]
        plant_ids = choices["vegetation_night"] if "vegetation_night" in choices else choices["lawn"]
        rows["SHRUB"] = [BUNDLE / materials[plant_ids[-1]]["file"]]
        rows["LAWN"] = [BUNDLE / materials[key]["file"] for key in plant_ids[:-1]]
        rows["WATER"] = [BUNDLE / materials[choices["water"][0]]["file"]]
        paving = choices.get("paving") or choices["dark_paving"]
        rows["PAVING"] = [BUNDLE / materials[key]["file"] for key in paving[:2]]
    return rows


def build_panel(style, preset, case, inventory, caption):
    sample_path = ROOT / preset["preview"]["file"]
    with Image.open(sample_path) as source:
        sample = source.convert("RGB")
    panel = Image.new("RGB", (sample.width, SAMPLE_TOP + sample.height), "white")
    draw = ImageDraw.Draw(panel)
    heading = ImageFont.load_default(size=30)
    label_font = ImageFont.load_default(size=23)
    draw.text((18, 26), caption, fill="#625E5A", font=heading)
    rows = legend_items(style, case, inventory)
    crowns = [inventory["crowns"][key] for key in preset["crowns"]]
    for row_index, role in enumerate(LEGEND_ROWS):
        top = 66 + row_index * ROW_HEIGHT
        if role == "TREE":
            draw.text((18, top + 28), role, fill="#625E5A", font=label_font)
            slot = min(105, 448 // len(crowns))
            for index, record in enumerate(crowns):
                with Image.open(BUNDLE / record["file"]) as source:
                    art = ImageOps.contain(source.convert("RGBA"), (slot - 8, 84), Image.Resampling.LANCZOS)
                opacity = record["source_layer_opacity"]
                alpha = art.getchannel("A").point(lambda value: (value * opacity + 127) // 255)
                panel.paste(art, (170 + index * slot, top + (84 - art.height) // 2), alpha)
            continue
        label = "PAVING" if role == "STRUCTURE" and "PAVING" in rows else role
        if label not in rows:
            continue
        paths = rows[label]
        draw.text((18, top + 28), label, fill="#625E5A", font=label_font)
        slot = 448 // len(paths)
        for index, path in enumerate(paths):
            with Image.open(path) as source:
                max_width, max_height = (245, 16) if label == "WALL" else (412, 75)
                art = ImageOps.contain(source.convert("RGBA"), (min(slot - 12, max_width), max_height),
                                       Image.Resampling.LANCZOS)
            panel.paste(art, (170 + index * slot, top + (75 - art.height) // 2), art)
    panel.paste(sample, (0, SAMPLE_TOP))
    preview_path = sample_path.with_suffix(".webp")
    panel.save(preview_path, lossless=True, method=6)
    return preview_path.relative_to(ROOT).as_posix()


def main():
    styles = read_json(ROOT / "references/style-profiles.json")["profiles"]
    inventory = read_json(BUNDLE / "preset-assets.json")
    cases = read_json(BUNDLE / "cases/index.json")["cases"]
    groups = {}
    for style in styles:
        ident = style["id"]
        preset = inventory["presets"][ident]
        board = style.get("source_board")
        group = f"图 {board}" if board else "独立预设"
        column = style.get("source_column")
        caption = CASE_TITLES[int(column) - 1] if column else ident.upper()
        preview = build_panel(style, preset, cases.get(preset["case"], {}), inventory, caption)
        name = style["name"]
        groups.setdefault(group, []).append((f"**{name}**<br>`{ident}`",
                                             f"[![{name}素材与彩平小样](../{preview})](../{preview})"))
    gallery = [
        "# 景观彩平选样图册",
        "",
        "每列顶部显示 CASE，下方按行展示该预设的素材，底部是 648 × 388 像素彩平小样。点击预览可看原尺寸。",
        "",
        "按名称或 ID 选择预设，例如 `python scripts/landscape_cli.py select-style woodland-pond --json`。",
    ]
    for group, cards in groups.items():
        columns = cards + [("", "")] * (3 - len(cards))
        titles, previews = zip(*columns)
        gallery.extend(["", f"## {group}", "", "| " + " | ".join(titles) + " |",
                        "| --- | --- | --- |", "| " + " | ".join(previews) + " |"])
    gallery.extend(["", "下载各套预设的树冠、地表和水纹切片。[素材清单](../assets/plan-library/preset-assets.json)",
                    "", "保存自己的色板、投影和线宽参数。[自定义预设](custom-style-presets.md)", ""])
    (ROOT / "references/style-gallery.md").write_text("\n".join(gallery), "utf-8")


if __name__ == "__main__":
    main()

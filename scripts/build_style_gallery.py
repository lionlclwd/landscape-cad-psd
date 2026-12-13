"""Generate comparable preview art for the built-in presets using one synthetic park."""

import json
import math
import random
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont

from style_asset_cases import select_case, source_case_palette
from surface_profiles import FINISHES

ROOT = Path(__file__).resolve().parents[1]
SIZE = (1120, 700)
LEGEND_ROWS = ("TREE", "SHRUB", "LAWN", "STRUCTURE", "WALL", "WATER", "VEHICLE", "UMBRELLA")
LAKE = [(457, 204), (560, 180), (675, 211), (727, 277), (695, 338), (593, 367),
        (483, 349), (411, 302), (397, 248)]
LOOP = [(330, 210), (426, 139), (598, 122), (772, 158), (876, 251),
        (842, 404), (699, 468), (494, 449), (350, 385), (293, 289)]
WEST = [(126, 161), (226, 144), (315, 182), (280, 260), (284, 350),
        (207, 379), (126, 326)]
SOUTH = [(111, 472), (212, 438), (331, 467), (426, 487), (525, 507),
         (549, 558), (515, 587), (103, 588)]
TREES = [(127, 173, 26), (171, 171, 22), (214, 161, 32), (264, 176, 24),
         (288, 199, 25), (184, 221, 34), (130, 246, 24), (222, 261, 28),
         (163, 297, 25), (238, 321, 30), (267, 354, 24), (125, 351, 22),
         (179, 344, 24), (111, 474, 24), (158, 484, 27), (208, 476, 29),
         (256, 500, 22), (300, 515, 27), (355, 539, 31), (416, 550, 22),
         (140, 559, 25), (224, 561, 22), (281, 569, 28), (517, 538, 21),
         (636, 545, 23), (699, 535, 27), (754, 526, 20), (844, 479, 25),
         (904, 439, 28), (935, 381, 21), (952, 326, 26), (971, 271, 20),
         (901, 167, 22), (833, 146, 19), (768, 122, 22), (696, 120, 15),
         (415, 136, 16), (365, 152, 21), (789, 358, 21), (762, 399, 17)]


def mix(first, second, amount):
    return tuple(round(a + (b - a) * amount) for a, b in zip(first, second, strict=True))


def curve(points, closed=True):
    padded = [points[-1], *points, *points[:2]] if closed else [points[0], *points, points[-1]]
    result = []
    for left, start, end, right in zip(padded, padded[1:], padded[2:], padded[3:]):
        for step in range(12):
            t = step / 12
            result.append(tuple(round(.5 * (2*b + (c-a)*t + (2*a-5*b+4*c-d)*t*t + (3*b-a-3*c+d)*t*t*t))
                                for a, b, c, d in zip(left, start, end, right, strict=True)))
    return [*result, result[0] if closed else points[-1]]


def ellipse(x, y, radius, height=None):
    height = radius if height is None else height
    return (x - radius, y - height, x + radius, y + height)


def render(profile):
    key = profile["id"]
    values = profile["render_preset"]
    selection = select_case(key, None)
    samples = source_case_palette(selection)[0] if selection["sheet"] else {}
    colors = {role: ImageColor.getrgb("#" + samples.get(role + "_hex", values[role + "_hex"]))
              for role in ("paper_bg", "site_base", "planting", "water", "paving", "accent")}
    paper, grass, beds, water, paving, accent = colors.values()
    finish = FINISHES[key]
    night = key == "luminous-nightscape"
    modern = key == "cloudwater-park"
    ink = (10, 25, 28) if night else (42, 64, 46)
    white = (247, 246, 234)
    rng = random.Random(714)
    image = Image.new("RGB", SIZE, paper)
    draw = ImageDraw.Draw(image)
    context = mix(paper, ink, .075)
    draw.rounded_rectangle((40, 63, 1079, 640), 37, fill=context)
    for x, y, width, height in [(56, 44, 104, 42), (178, 42, 65, 31), (264, 58, 109, 34),
                                 (696, 48, 85, 32), (826, 53, 69, 34), (936, 42, 116, 47),
                                 (82, 624, 135, 36), (259, 636, 83, 28), (850, 625, 101, 37)]:
        draw.rectangle((x+3, y+4, x+width+3, y+height+4), fill=mix(paper, ink, .24))
        draw.rectangle((x, y, x+width, y+height), fill=mix(paper, ink, .14), outline=mix(paper, ink, .29))
    site = (76, 103, 1044, 609)
    draw.rounded_rectangle((80, 111, 1050, 619), 34, fill=mix(context, ink, .35))
    draw.rounded_rectangle(site, 32, fill=grass, outline=mix(grass, ink, .55), width=2)
    if key == "fine-leaf-lawn":
        for x in range(102, 1023, 18):
            draw.rectangle((x, 105, x+7, 606), fill=mix(grass, white, .13))
    for _ in range(round(500 + finish["turf_rms"] * 170)):
        x, y = rng.randint(104, 1016), rng.randint(107, 601)
        color = mix(grass, rng.choice((ink, white)), rng.uniform(.05, .19))
        draw.ellipse(ellipse(x, y, rng.randint(1, 3), 1), fill=color)
    for points in (WEST, SOUTH):
        draw.polygon(curve(points), fill=mix(grass, beds, .72))
        draw.line(curve(points), fill=mix(grass, ink, .37), width=2)
    if modern:
        draw.polygon(curve([(552, 458), (665, 468), (779, 445), (854, 400),
                            (912, 411), (842, 506), (749, 551), (608, 542)]), fill=mix(grass, beds, .78))
    paths = [curve(LOOP), curve([(78, 409), (219, 420), (345, 379), (416, 356)], False),
             curve([(841, 400), (916, 469), (965, 525), (994, 604)], False)]
    for path in paths:
        draw.line(path, fill=mix(paving, ink, .56), width=34, joint="curve")
        draw.line(path, fill=paving, width=28, joint="curve")
        draw.line(path, fill=mix(paving, white, .32), width=2)
    court = (850, 199, 997, 320)
    draw.rounded_rectangle(court, 11, fill=paving, outline=mix(paving, ink, .42), width=2)
    for y in range(209, 317, 13):
        draw.line((856, y, 991, y), fill=mix(paving, ink, .17))
        for x in range(870 + (y % 2) * 8, 982, 22):
            draw.line((x, y, x, min(y+12, 316)), fill=mix(paving, ink, .2))
    draw.rectangle((870, 220, 925, 276), fill=mix(paving, ink, .55))
    draw.rectangle((866, 216, 920, 270), fill=mix(paving, white, .55), outline=mix(paving, ink, .48), width=2)
    draw.polygon(curve(LAKE), fill=water)
    draw.line(curve(LAKE), fill=mix(water, white, .67), width=5, joint="curve")
    lake_mask = Image.new("L", SIZE)
    ImageDraw.Draw(lake_mask).polygon(curve(LAKE), fill=255)
    water_layer = image.copy()
    wave = ImageDraw.Draw(water_layer)
    if key == "blue-lake-ripples":
        for radius in range(22, 220, 14):
            wave.ellipse(ellipse(557, 270, radius, radius*.54), outline=mix(water, white, .35), width=2)
    elif finish["water_rms"]:
        for _ in range(165):
            x, y = rng.randint(393, 724), rng.randint(184, 365)
            wave.arc((x, y, x+rng.randint(13, 74), y+12), 192, 338,
                     fill=mix(water, white, rng.uniform(.12, .35)), width=2)
    image.paste(water_layer, mask=lake_mask)
    draw = ImageDraw.Draw(image)
    draw.line(curve(LAKE), fill=mix(water, white, .67), width=3, joint="curve")
    draw.line((406, 244, 406, 300, 445, 300), fill=mix(paving, accent, .45), width=9, joint="curve")
    if night:
        glow = Image.new("RGBA", SIZE)
        halo = ImageDraw.Draw(glow)
        for path in paths:
            halo.line(path, fill=(*accent, 170), width=10)
        image.paste(glow.filter(ImageFilter.GaussianBlur(12)), mask=glow.getchannel("A").filter(ImageFilter.GaussianBlur(12)))
        for path in paths:
            draw.line(path, fill=mix(accent, paving, .34), width=2)
        for x, y in paths[0][::8]:
            draw.ellipse(ellipse(x, y, 3), fill=accent)
        draw.line(curve(LAKE), fill=(79, 158, 174), width=3)
    for x, y, radius in TREES:
        draw.ellipse(ellipse(x+radius*.25, y+radius*.35, radius*.94), fill=mix(grass, ink, .61 if night else .47))
    for index, (x, y, radius) in enumerate(TREES):
        base = mix(beds, ink, .33 + (index % 4) * .11)
        if key in ("light-leaf-border", "fine-leaf-lawn", "warm-canopy-court", "blue-lake-ripples") and index % 8 == 3:
            base = mix(accent, beds, .16)
        if night:
            base = mix((54, 81, 69), grass, (index % 5) / 9)
        highlight = mix(base, grass if not night else (142, 150, 90), .54)
        if values["texture_mode"] == "flat_vector_clean":
            draw.ellipse(ellipse(x, y, radius), fill=base, outline=mix(base, white, .38), width=2)
            draw.ellipse(ellipse(x-4, y-5, radius*.59), fill=highlight)
            continue
        draw.ellipse(ellipse(x, y, radius*.84), fill=base)
        for petal in range(9):
            angle = petal * math.tau / 9
            px, py = x + math.cos(angle)*radius*.55, y + math.sin(angle)*radius*.55
            draw.ellipse(ellipse(px, py, radius*rng.uniform(.28, .51)), fill=mix(base, highlight, rng.uniform(.1, .9)))
        for _ in range(round(20 * finish["canopy"])):
            angle, reach = rng.random()*math.tau, radius*.8*rng.random()
            px, py = x + math.cos(angle)*reach, y + math.sin(angle)*reach
            draw.ellipse(ellipse(px, py, rng.uniform(1.0, 3.7)), fill=mix(highlight, white, rng.uniform(.11, .43)))
        if modern and index % 3 == 0:
            for branch in range(5):
                angle = branch * math.tau / 5
                draw.line((x, y, x+math.cos(angle)*radius*.71, y+math.sin(angle)*radius*.71), fill=white, width=2)
    draw.line((954, 566, 1014, 566), fill=mix(paper, ink, .7), width=2)
    for x in (954, 984, 1014):
        draw.line((x, 561, x, 570), fill=mix(paper, ink, .7), width=2)
    return image, colors


def legend_panel(profile, plan, colors):
    key = profile["id"]
    selection = select_case(key, None)
    roles = set(selection["roles"])
    if not selection["sheet"]:
        roles = {"TREE", "SHRUB", "LAWN", "WATER"}
        if key == "luminous-nightscape":
            roles |= {"STRUCTURE", "WALL"}
    if any(role.startswith("TREE") for role in roles):
        roles.add("TREE")
    panel = Image.new("RGB", (600, 797), "white")
    draw = ImageDraw.Draw(panel)
    font = ImageFont.load_default(size=20)
    rng = random.Random(29)
    grass, shrub = colors["site_base"], colors["planting"]
    water, stone, accent = colors["water"], colors["paving"], colors["accent"]
    ink = (48, 56, 49)
    for index, role in enumerate(LEGEND_ROWS):
        y = 19 + index * 49
        draw.text((16, y + 10), role, font=font, fill="#565A55")
        if role not in roles:
            continue
        if role == "TREE":
            for sample, (cx, cy, radius) in enumerate((TREES[1], TREES[5], TREES[9], TREES[26])):
                size = min(radius - 3, 23)
                crown = plan.crop((cx-size, cy-size, cx+size, cy+size)).resize((43, 43), Image.Resampling.LANCZOS)
                mask = Image.new("L", crown.size)
                ImageDraw.Draw(mask).ellipse((0, 0, 42, 42), fill=255)
                panel.paste(crown, (160 + sample * 62, y - 2), mask)
        elif role in ("SHRUB", "LAWN"):
            count = 3 if role == "SHRUB" else 2 if key == "cloudwater-park" else 1
            base = shrub if role == "SHRUB" else grass
            for sample in range(count):
                x = 160 + sample * 88
                fill = mix(base, (232, 235, 206), .15 * sample)
                draw.rectangle((x, y + 3, x + 75, y + 34), fill=fill)
                for _ in range(170):
                    px, py = rng.randint(x, x + 75), rng.randint(y + 3, y + 34)
                    draw.point((px, py), mix(fill, rng.choice((ink, (252, 250, 238))), .19))
                if role == "LAWN" and key == "fine-leaf-lawn":
                    for offset in range(5, 75, 10):
                        draw.line((x+offset, y+3, x+offset, y+34), fill=mix(fill, ink, .21), width=2)
        elif role == "STRUCTURE":
            draw.rectangle((160, y + 2, 280, y + 34), fill=mix(stone, ink, .65))
            for x in range(163, 280, 8):
                draw.rectangle((x, y + 2, x + 4, y + 34), fill=mix(stone, accent, .36))
        elif role == "WALL":
            draw.rectangle((160, y + 15, 276, y + 24), fill=mix(stone, ink, .5))
            draw.rectangle((160, y + 12, 276, y + 18), fill=stone, outline=mix(stone, ink, .55))
        elif role == "WATER":
            surface = plan.crop((466, 211, 642, 339)).resize((86, 34), Image.Resampling.LANCZOS)
            panel.paste(surface, (160, y + 1))
            draw.rectangle((160, y + 1, 246, y + 35), outline=mix(water, ink, .38))
        elif role == "VEHICLE":
            draw.rounded_rectangle((166, y + 9, 232, y + 29), 6, fill=stone, outline=ink, width=2)
            draw.rounded_rectangle((181, y + 11, 215, y + 27), 4, fill=mix(water, stone, .52), outline=ink)
        else:
            points = [(166, y + 7), (188, y + 7), (188, y + 29), (166, y + 29)]
            draw.polygon(points, fill=mix(stone, accent, .28), outline=ink)
            draw.line([points[0], points[2]], fill=ink)
            draw.line([points[1], points[3]], fill=ink)
    draw.line((16, 417, 583, 417), fill="#C6CBC5")
    panel.paste(plan.resize((570, 356), Image.Resampling.LANCZOS), (15, 426))
    return panel


def main():
    profiles = json.loads((ROOT / "references/style-profiles.json").read_text("utf-8"))["profiles"]
    presets = json.loads((ROOT / "assets/plan-library/preset-assets.json").read_text("utf-8"))["presets"]
    output = ROOT / "assets/style-previews"
    output.mkdir(parents=True, exist_ok=True)
    groups = {}
    for profile in profiles:
        ident = profile["id"]
        plan, colors = render(profile)
        legend_panel(profile, plan, colors).save(output / f"{ident}.webp", quality=92, method=6)
        name = profile["name"]
        board = profile.get("source_board")
        group = f"图 {board}" if board else "独立预设"
        column = profile.get("source_column")
        case = ("CASE ONE", "CASE TWO", "CASE THREE")[int(column)-1] if column else ""
        preview = presets[ident]["preview"]["file"]
        reference = (f"![{name}彩平小样](../{preview})"
                     f"<br>[分类图例](../assets/style-previews/{ident}.webp)")
        title = f"**{name}** · `{ident}`"
        groups.setdefault(group, []).append((f"{case}<br>{title}" if case else title, reference))
    gallery = [
        "# 景观彩平选样图册", "",
        "每列显示预设名称、ID 和 648 × 388 像素的彩平小样。按名称或 ID 选择，例如 `python scripts/landscape_cli.py select-style woodland-pond --json`。",
    ]
    for group, cards in groups.items():
        titles, references = zip(*cards)
        if len(cards) == 2:
            titles, references = (*titles, ""), (*references, "")
        gallery.extend(["", f"## {group}", "", "| " + " | ".join(titles) + " |",
                        "| --- | --- | --- |", "| " + " | ".join(references) + " |"])
    gallery += ["", "下载树冠、地表与水纹切片时，可按预设 ID 查询 [素材清单](../assets/plan-library/preset-assets.json)。",
                "", "用户可以保存自己的色板、投影和线宽参数。[自定义预设](custom-style-presets.md)", ""]
    (ROOT / "references/style-gallery.md").write_text("\n".join(gallery), "utf-8")


if __name__ == "__main__":
    main()

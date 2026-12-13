"""Quick seasonal planting proof from a registered print board, without running CAD or Photoshop."""
import argparse
import math
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from landscape_elements import GROUND_OBSTACLES
from planting_design import (SEASONS, SEASON_NAMES, TIERS, board_geometry, design_planting, eligible_beds,
                             palette_crowns, project_settings, set_season, visible_crowns)
from prepare_print_board import apply_style_recipe, color_mask, int_bounds, read, write
from trained_plan_assets import bind_crowns, displayed_crown, resolve_library, rendered_crown
from style_asset_cases import apply_case


def paint_shapes(canvas, rows, frame, zoom):
    for row in rows:
        loops = [[((x-frame[0])*zoom, (y-frame[1])*zoom) for x, y in ring] for ring in row["loops"]]
        l, t, r, b = int_bounds(loops)
        clip = max(0, l), max(0, t), min(canvas.width, r), min(canvas.height, b)
        if clip[0] < clip[2] and clip[1] < clip[3]:
            canvas.paste("#"+row["color"], clip, color_mask(loops, clip))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("work", "brief", "options", "output"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--all-seasons", action="store_true")
    parser.add_argument("--focus", help="Crop the preview to a reviewed planting bed")
    parser.add_argument("--width", type=int, default=900, help="Maximum long edge per map in pixels")
    parser.add_argument("--style-recipe", type=Path)
    args = parser.parse_args()
    if not 128 <= args.width <= 4000:
        parser.error("width must be between 128 and 4000 pixels")
    start = time.perf_counter()
    reg = read(args.work/"registration.json")
    job = read(args.work/"print-job.json")
    cfg = read(args.brief)
    scale = reg["cad_to_sheet"][0][0]
    factor = cfg["dpi"]/25.4*1000/cfg["scale"]/cfg["source_px_per_m"]
    if (cfg["dwg_sha256"] != reg["source_dwg_sha256"] or not math.isclose(factor*cfg["source_px_per_m"], scale)
            or any(not math.isclose(a,b) for a,b in zip([factor,*cfg['map_offset']], reg["source_to_sheet"]))):
        raise ValueError("Registered board and project brief use different CAD or sheet coordinates")
    recipe = reg.get("applied_style_recipe")
    if args.style_recipe:
        cfg, recipe = apply_style_recipe(cfg, args.style_recipe)
    elif recipe and recipe.get("crown_treatment"):
        cfg["training"]["crown_treatment"] = recipe["crown_treatment"]
    settings = project_settings(read(args.options),cfg,args.brief,recipe)
    apply_case(cfg["training"],settings["style_palette"]["asset_case"])
    names = reg["group_names"]
    geom = board_geometry(job["layers"], names)
    cad = [{k: row[k] for k in ("handle","center","r")} for row in reg["trees"]]
    frame = cfg["map_frame"]
    plan = design_planting(geom, cad, frame, scale, settings)
    if args.focus:
        beds = eligible_beds(geom, settings, frame)
        if args.focus not in beds:
            raise ValueError(f"Focus bed is outside the selected planting area: {args.focus}")
        l,t,r,b = beds[args.focus].bounds
        pad = 4*scale
        frame = max(frame[0],l-pad), max(frame[1],t-pad), min(frame[2],r+pad), min(frame[3],b+pad)
    zoom = args.width / max(frame[2]-frame[0], frame[3]-frame[1])
    size = tuple(max(1,round(d*zoom)) for d in (frame[2]-frame[0],frame[3]-frame[1]))
    base = Image.new("RGBA", size, "#"+cfg["solid"])
    for key in ("water_context","underlay","site","fields","parking","paving","landscape","planting","extra","court_base",
                "hardscape_paving","walls","wall_tops","rocks","planter_rims",*GROUND_OBSTACLES):
        paint_shapes(base, geom.get(key, []), frame, zoom)
    court_lines = next((g["children"] for g in job["layers"] if g["name"]==names.get("court_lines")), [])
    track_edging = next((g["children"] for g in job["layers"] if g["name"]==names.get("track_edging")), [])
    library = resolve_library(args.brief,cfg,palette_crowns(settings))
    seasons = SEASONS if args.all_seasons else (settings["season"],)
    images = []
    for season in seasons:
        set_season(plan, season)
        board = base.copy()
        paint_shapes(board, plan["ground"], frame, zoom)
        paint_shapes(board, track_edging, frame, zoom)
        paint_shapes(board, court_lines, frame, zoom)
        crowns = [dict(t) for t in visible_crowns(plan,cad)]
        bind_crowns(crowns, cfg, library, args.output)
        cache = {}
        for tree in sorted(crowns, key=lambda t: ("low","mid","high").index(t["tier"])+1 if "tier" in t else 0):
            x,y = tree["center"]
            side = max(1,round(tree["diameter"]*zoom))
            left,top = round((x-frame[0])*zoom-side/2),round((y-frame[1])*zoom-side/2)
            if left+side<=0 or top+side<=0 or left>=base.width or top>=base.height:
                continue
            if tree["stamp"] not in cache:
                cache[tree["stamp"]] = displayed_crown(rendered_crown(tree,side),tree.get("layer_opacity",255))
            board.alpha_composite(cache[tree["stamp"]],(left,top))
        images.append(board.convert("RGB"))
    set_season(plan,settings["season"])
    # Keep the saved plan in the originally requested season, including four-panel runs.
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    target = out/("四季配植对照.png" if args.all_seasons else SEASON_NAMES[seasons[0]]+"季配植.png")
    if target.exists() or (out/"planting-plan.json").exists():
        raise FileExistsError("Choose a fresh preview directory")
    font = ImageFont.truetype("msyh.ttc",18)
    heading = ImageFont.truetype("msyhbd.ttc",25)
    cols = 2 if args.all_seasons else 1
    cell_w = max(base.width,480)
    gutter, header, label = 18, 84, 36
    adjusted_symbols = any(t.get("symbol_scale",1) != 1 for t in crowns)
    if adjusted_symbols:
        header += 26
    rows = len(seasons)//cols
    paper = Image.new("RGB", (gutter+(cell_w+gutter)*cols,header+rows*(label+base.height+gutter)), "#F6F5EF")
    draw = ImageDraw.Draw(paper)
    title = f"{cfg['title']} · {settings['style_palette']['name']}" + (f"  /  {args.focus}" if args.focus else "")
    draw.text((gutter,8), title, fill="#263B32",font=heading)
    quantities = "  /  ".join(str(plan["tier_counts"][tier]) for tier in TIERS)
    caption = f"全图高 / 中 / 低  {quantities} 株    地被 {settings['ground_cover']:.0%}    原树显示 {plan['visible_cad_count']} 株"
    draw.text((gutter,48), caption, fill="#40594A",font=font)
    if adjusted_symbols:
        draw.text((gutter,74), "树圈按图面缩放，实尺冠幅见苗木规格", fill="#40594A",font=font)
    for i, (season, image) in enumerate(zip(seasons,images)):
        x,y = gutter+(i%cols)*(cell_w+gutter), header+(i//cols)*(label+base.height+gutter)
        draw.text((x,y), SEASON_NAMES[season]+"季", fill="#334D3E",font=heading)
        paper.paste(image,(x,y+label))
    paper.save(target)
    write(out/"planting-plan.json",plan)
    print(f"{target}  {len(plan['trees'])} proposals, {len(seasons)} season(s), {time.perf_counter()-start:.3f} s")


if __name__ == "__main__":
    main()

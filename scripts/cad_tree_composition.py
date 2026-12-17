"""Resolve planting forms, nursery crowns and seasonal artwork at registered CAD stems."""
import colorsys
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
import shapely
from PIL import Image
from shapely.geometry import LineString, Point, box

from planting_design import ring_shape
from planting_stock import STOCK, dimension
from style_asset_cases import covered_tree_choices, crown_accents_for_size


def _grid(points, spacing):
    if len(points)<4 or spacing<=0:
        return False
    offsets=points-points[0]
    lengths=np.linalg.norm(offsets,axis=1)
    for offset in offsets[np.argsort(lengths)[1:7]]:
        length=np.linalg.norm(offset)
        if not length:
            continue
        axis=offset/length
        labels=[]
        for direction in (axis,[-axis[1],axis[0]]):
            values=points@direction
            bins=[]
            indices=np.zeros(len(points),dtype=int)
            for index in np.argsort(values):
                current=values[index]
                if not bins or current-bins[-1][0]>spacing*.20:
                    bins.append([])
                bins[-1].append(current)
                indices[index]=len(bins)-1
            gaps=np.diff([np.mean(row) for row in bins])
            if len(bins)<2 or len(bins)>len(points)//2 or min(gaps)<spacing*.6 or max(gaps)>min(gaps)*1.35:
                break
            labels.append(indices)
        if len(labels)==2:
            cells=set(zip(*labels))
            if len(cells)==len(points) and len(cells)>=.8*(max(labels[0])+1)*(max(labels[1])+1):
                return True
    return False


def planting_form(points, scene):
    size=len(points)
    if size<3:
        return "孤植" if size==1 else "双株丛植"
    points=np.asarray(points,dtype=float)
    distances=np.linalg.norm(points[:,None]-points[None,:],axis=2)
    np.fill_diagonal(distances,np.inf)
    spacing=float(np.median(distances.min(axis=1)))
    centered=points-points.mean(axis=0)
    axes=np.linalg.svd(centered,full_matrices=False)[2]
    along,across=np.ptp(centered@axes.T,axis=0)
    if _grid(points,spacing):
        return "树阵"
    if along>0 and across<=.25*spacing:
        return "列植"
    if scene in ("遮蔽绿带","林缘","停车与场边") and size>=6 and along>=2.7*max(across,spacing) and across>=.6*spacing:
        return "林带"
    return "丛植" if size<=5 else "群植"


def _clusters(rows, polygon, link_px):
    points=[Point(row["center"]) for row in rows]
    index=shapely.STRtree(points)
    pending=set(range(len(rows)))
    while pending:
        queue=[min(pending)]
        pending.remove(queue[0])
        for current in queue:
            for neighbor in sorted(index.query(points[current],predicate="dwithin",distance=link_px)):
                if neighbor not in pending:
                    continue
                if polygon is not None and not polygon.covers(LineString([points[current],points[neighbor]])):
                    continue
                pending.remove(neighbor)
                queue.append(neighbor)
        yield [rows[index] for index in queue]


def _grade_limits(grade):
    return [dimension(grade,"crown_m",0),dimension(grade,"crown_m",math.inf)]


def _reviewed_grid(grid, stems):
    if len(grid)<2 or min(map(len,grid))<2 or len(set(map(len,grid)))!=1:
        raise ValueError("A reviewed tree array needs at least two rows and two columns")
    positions=np.array([[stems[key]["center"] for key in row] for row in grid])
    axes=[]
    for dim in (0,1):
        steps=np.diff(positions,axis=dim).reshape(-1,2)
        lengths=np.linalg.norm(steps,axis=1)
        if min(lengths)<=0 or max(lengths)>1.4*min(lengths):
            raise ValueError("The registered array has inconsistent row or column spacing")
        directions=steps/lengths[:,None]
        axis=directions.mean(axis=0)
        if min(directions@axis)<.90:
            raise ValueError("Tree array axes are not aligned")
        axes.append(axis/np.linalg.norm(axis))
    if abs(axes[0]@axes[1])>.4:
        raise ValueError("Tree array row and column directions do not form a grid")


def prepare_stems(trees, geom, details, spec, settings, ppm):
    if not trees:
        return
    book=json.loads(STOCK.read_text("utf8"))
    strata=json.loads(STOCK.with_name("planting-strata.json").read_text("utf8"))["trees"]
    palette=json.loads(STOCK.with_name("canopy-species.json").read_text("utf8"))
    traits={**palette["species"],**spec.get("species",{})}
    scenes={**palette["scenes"],**spec.get("scenes",{})}
    beds={key:scene for scene,keys in spec.get("scene_beds",{}).items() for key in keys}
    if not beds:
        for row in geom.get("fields",[])+geom.get("planting",[]):
            name=row["name"]
            for phrase,scene in (("停车","停车与场边"),("林带","遮蔽绿带"),("林下","林缘"),
                                 ("花池","近人节点"),("草坪","开敞草坪"),("草地","开敞草坪"),("种植","林缘")):
                if phrase in name and not any(term in name for term in ("硬地","车行道","铺装")):
                    beds[name.split()[0]]=scene
                    break
    areas={row["name"].split()[0]:ring_shape(row["loops"]) for row in geom.get("fields",[])+geom.get("planting",[])
           if row["name"].split()[0] in beds}
    if beds.keys()-areas.keys():
        raise ValueError(f"Planting zone absent from CAD: {sorted(beds.keys()-areas.keys())}")
    pits={row["tree"] for row in details.get("planters",[])}
    per_stem=spec.get("stems",{})
    row_by_handle={}
    stems={tree["handle"]:tree for tree in trees}
    for row in spec.get("rows",[]):
        if "grid" in row:
            _reviewed_grid(row["grid"],stems)
        handles=[key for line in row["grid"] for key in line] if "grid" in row else row["handles"]
        for handle in handles:
            if handle in row_by_handle:
                raise ValueError(f"Duplicate stem in reviewed tree rows: {handle}")
            row_by_handle[handle]=row
    if (set(per_stem)|set(row_by_handle))-{tree["handle"] for tree in trees}:
        raise ValueError("Reviewed planting stem missing from registered CAD")
    fixed=(settings or {}).get("cad_species",{})
    season=(settings or {}).get("season",spec.get("season","summer"))
    if season not in ("spring","summer","autumn","winter") or not math.isfinite(ppm) or ppm<=0:
        raise ValueError("Invalid planting season or CAD scale")
    court=shapely.union_all([ring_shape(row["loops"]) for row in geom.get("court_base",[])])
    frontage=shapely.union_all([ring_shape(row["loops"]) for key in ("parking","paving") for row in geom.get(key,[])])
    zones=defaultdict(list)
    for tree in sorted(trees,key=lambda row:row["handle"]):
        point=Point(tree["center"])
        bed=min(areas,key=lambda key:(areas[key].distance(point),key)) if areas else ""
        tree.update(design_zone=bed,planting_scene=beds.get(bed,spec.get("default_scene","开敞草坪")))
        run=row_by_handle.get(tree["handle"])
        zones[(bed,"") if run is None else ("",run["id"])].append(tree)
    for (bed,run_id),rows in zones.items():
        polygon=areas[bed].buffer(.15*ppm) if bed else None
        for group in ([rows] if run_id else _clusters(rows,polygon,spec.get("link_m",10)*ppm)):
            scene=group[0]["planting_scene"]
            form=planting_form(np.array([row["center"] for row in group])/ppm,scene)
            if run_id:
                form="树阵" if "grid" in row_by_handle[group[0]["handle"]] else "列植"
            group_id=run_id or min(row["handle"] for row in group)
            ranked=sorted(group,key=lambda t:(Point(t["center"]).distance(frontage) if not frontage.is_empty else 0,t["handle"]))
            for position,tree in enumerate(ranked):
                override=per_stem.get(tree["handle"],{})
                role="main"
                if form in ("列植","树阵") or tree["handle"] in pits:
                    role="row"
                elif len(group)==1:
                    role="specimen"
                elif len(group)>=3 and position<max(1,len(group)//3):
                    role="edge"
                design=scenes["停车与场边" if tree["handle"] in pits else scene]
                project_name=fixed.get(tree["handle"]) or override.get("species") or tree.get("species")
                name=project_name or override.get("proposed_species") or row_by_handle.get(tree["handle"],{}).get("species") or design[role]
                schedule=(settings or {}).get("stock_schedule",{})
                approved=spec.get("stock",{}) if spec.get("stock_basis")=="project" else (
                    schedule if (settings or {}).get("stock_basis")=="project" else {})
                if approved and name not in approved and not (project_name or override.get("stock")):
                    preferred=traits.get(name,{})
                    names=[candidate for candidate in approved if candidate in traits]
                    if names:
                        name=max(names,key=lambda candidate:(traits[candidate]["habit"]==preferred.get("habit"),
                                     traits[candidate].get("autumn")==preferred.get("autumn"),
                                     traits[candidate].get("green")==preferred.get("green")))
                trait=traits.get(name,{})
                project_grade=override.get("stock") or spec.get("stock",{}).get(name)
                if not project_grade and (settings or {}).get("stock_basis")=="project" and name in schedule:
                    if len(schedule[name])!=1:
                        raise ValueError(f"Select the project grade for CAD stem {tree['handle']} ({name})")
                    project_grade=schedule[name][0]
                if project_grade:
                    grade=project_grade
                    basis=grade["source"]
                    label=grade["label"]
                else:
                    if spec.get("stock_basis")=="project" or (settings or {}).get("stock_basis")=="project":
                        raise ValueError(f"Missing project nursery grade for {name} / {tree['handle']}")
                    ref=override.get("grade",trait.get("grade"))
                    grade=book["grades"].get(ref)
                    if not grade or grade["species"]!=name:
                        raise ValueError(f"Supply the reviewed nursery dimensions for {name} / {tree['handle']}")
                    basis=f"技能库方案建议 · {book['drawing']} {ref}"
                    label=grade["label"]
                lower,upper=_grade_limits(grade)
                if tree.get("measured_crown_m") is not None:
                    if not tree.get("measurement_source"):
                        raise ValueError(f"Measured crown for {tree['handle']} requires its survey source")
                    lower=upper=dimension(tree,"measured_crown_m")
                    basis=tree["measurement_source"]
                if trait.get("habit") not in ("常绿","落叶","半常绿"):
                    raise ValueError(f"Supply leaf habit for {name}")
                tone=trait.get(season,trait.get("green","middle"))
                belt=spec.get("belts",{}).get(bed) if polygon is not None and areas[bed].covers(Point(tree["center"])) else None
                tree.update(species=name,planting_form=override.get("form","林带" if belt else form),local_form=form,planting_group=group_id,
                            species_basis=basis,species_origin="项目指定" if project_name else "方案建议",
                            selectable_grade=not project_grade and not override.get("grade") and not tree.get("measured_crown_m"),
                            stock_label=label,leaf_habit=trait["habit"],foliage_role=tone,
                            foliage_season=season,seasonal_leaf=trait.get("autumn",""),stock_range_m=[lower,upper],
                            planting_purpose=override.get("purpose") or belt or trait.get("use",design[role]),cad_radius_px=tree.get("cad_radius_px",tree["r"]),
                            crown_m=upper if role=="specimen" else dimension({"crown_m":[lower,upper]},"crown_m"),
                            height_m=dimension(grade,"height_m"))
    points=[Point(tree["center"]) for tree in trees]
    index=shapely.STRtree(points)
    maximum=max(tree["crown_m"] for tree in trees)
    for tree,point in zip(trees,points):
        limit=math.inf if court.is_empty else 2*point.distance(court)/ppm
        tree["court_limit_m"]=None if math.isinf(limit) else round(limit,3)
        if tree["design_zone"] in spec.get("contain_crowns",[]):
            area=areas[tree["design_zone"]]
            if not area.covers(point):
                raise ValueError(f"Stem outside the crown containment bed: {tree['handle']}")
            limit=min(limit,2*point.distance(area.boundary)/ppm)
        for other in index.query(point,predicate="dwithin",distance=maximum*ppm):
            neighbor=trees[other]
            if neighbor is tree:
                continue
            distance=point.distance(points[other])/ppm
            limit=min(limit,distance)
        low,high=tree["stock_range_m"]
        smaller=strata.get(tree["species"])
        if tree["selectable_grade"] and smaller and smaller["crown_m"]<low and limit<low:
            low=high=smaller["crown_m"]
            tree.update(stock_range_m=[low,high],height_m=smaller["height_m"],stock_label=tree["species"]+" · 备选小冠规格",
                        species_basis="技能库方案建议 · "+smaller["source"],crown_m=low)
        target=min(tree["crown_m"],limit)
        tree["crown_m"]=max(low,min(high,math.floor(target*10+1e-7)/10))
    by_row=defaultdict(list)
    for tree in trees:
        if tree["planting_form"] in ("列植","树阵") and tree["selectable_grade"]:
            by_row[tree["planting_group"],tree["species"],tuple(tree["stock_range_m"])].append(tree)
    for row in by_row.values():
        shared=min(tree["crown_m"] for tree in row)
        for tree in row:
            tree["crown_m"]=shared
    for tree in trees:
        tree["r"]=tree["crown_m"]*ppm/2
    for tree,point in zip(trees,points):
        gaps=[(point.distance(points[j])/ppm-(tree["crown_m"]+trees[j]["crown_m"])/2,trees[j]["handle"])
              for j in index.query(point,predicate="dwithin",distance=(maximum+2)*ppm) if trees[j] is not tree]
        gap,neighbor=min(gaps,default=(None,None))
        tree["near_gap_m"]=None if gap is None else round(gap,3)
        tree["near_handle"]=neighbor


def bind_species_symbols(trees, selection, library, threshold, bindings):
    def rgb(key):
        with Image.open(library["crowns"][key]["file"]) as image:
            pixels=np.asarray(image.convert("RGBA"))
            alpha=pixels[:,:,3]
            return np.median(pixels[:,:,:3][alpha>alpha.max()*.6],axis=0)/255
    colors={key:rgb(key) for key in selection["allowed"]}
    for tree in trees:
        large=round(2*tree["r"]*tree.get("symbol_scale",1))>=threshold
        green=sorted(selection["large_crowns" if large else "small_crowns"],
                     key=lambda key:float(colors[key]@np.array([.213,.715,.072])))
        warm=crown_accents_for_size(selection,large)
        tone=tree["foliage_role"]
        suitable=[]
        if tone in ("gold","red"):
            for key in warm:
                hue,saturation,_=colorsys.rgb_to_hsv(*colors[key])
                if saturation>.12 and (("gold" if 25<=hue*360<=85 else "red" if hue*360<25 or hue*360>=330 else "")==tone):
                    suitable.append(key)
        green_role=tone if tone in ("deep","middle","light") else "light"
        ranks={"deep":0,"middle":1,"light":2}
        bins=np.array_split(np.arange(len(green)),3)
        slots=bins[ranks[green_role]]
        rank=round(ranks[green_role]*(len(green)-1)/2)
        choices=suitable or [green[index] for index in slots] or [green[rank]]
        explicit=bindings.get(tree["species"])
        if explicit:
            if explicit not in selection["allowed"]:
                raise ValueError(f"Seasonal crown outside selected CASE for {tree['species']}")
            choices=[explicit]
        tree["crown_options"]=choices
        tree["style_asset_id"]=choices[0]
        tree["foliage_fallback"]=bool(tone in ("gold","red") and not suitable and not explicit)
    for tree,key in zip(trees,covered_tree_choices(trees,selection["allowed"])):
        tree["style_asset_id"]=key


def describe_proposals(plan, spec, ppm):
    traits={**json.loads(STOCK.with_name("canopy-species.json").read_text("utf8"))["species"],**spec.get("species",{})}
    season=plan["settings"]["season"]
    cohorts=defaultdict(list)
    for tree in plan["trees"]:
        cohorts[tree["grove"]].append(tree)
    for grove,rows in cohorts.items():
        form=planting_form(np.array([tree["center"] for tree in rows])/ppm,"林缘")
        for tree in rows:
            trait=traits.get(tree["species"],{})
            tree.update(planting_form=form,planting_group=str(grove),leaf_habit=trait.get("habit","待核"),
                        foliage_role=trait.get(season,trait.get("green","middle")),foliage_season=season)


def scale_feature_trees(trees, spec, settings, geom, frame, ppm):
    if not trees:
        return
    aims={"主景树":1.60,"孤植树":1.30,**spec.get("role_display_scale",{})}
    if any(type(value) not in (float,int) or not math.isfinite(value) or value<1 for value in aims.values()):
        raise ValueError("Focal and solitary crown scale must be finite and at least one")
    manual={group:{**spec.get("crown_display_scale",{}).get(group,{}),
                   **(settings or {}).get("crown_display_scale",{}).get(group,{})} for group in ("trees","species")}
    points=[Point(row["center"]) for row in trees]
    index=shapely.STRtree(points)
    sheet=box(*frame)
    protected=shapely.union_all([ring_shape(row["loops"]) for group in ("court_base","walls","water_context")
                                 for row in geom.get(group,[])])
    radii=[]
    candidates=[]
    for position,tree in enumerate(trees):
        role=spec.get("stems",{}).get(tree["handle"],{}).get("role")
        role=role or ("孤植树" if tree.get("planting_form")=="孤植" else "常规")
        explicit=manual.get("trees",{}).get(tree["handle"],manual.get("species",{}).get(tree["species"]))
        scale=1.0 if explicit is None else explicit
        if type(scale) not in (int,float) or not math.isfinite(scale) or scale<=0:
            raise ValueError("Invalid explicit display scale on "+tree["handle"])
        tree.update(graphic_role=role,role_symbol_scale=scale,symbol_scale=scale)
        radii.append(tree["r"]*scale)
        if explicit is None and aims.get(role,1)>1:
            candidates.append(position)
    maximum=max(max(radii),max(row["r"] for row in trees)*max(aims.values()))
    gap=.2*ppm
    for position in sorted(candidates,key=lambda idx:(trees[idx]["graphic_role"]!="主景树",-trees[idx]["r"],trees[idx]["handle"])):
        tree=trees[position]
        radius=tree["r"]
        point=points[position]
        target=aims[tree["graphic_role"]]
        limit=min(radius*target,sheet.boundary.distance(point)) if sheet.covers(point) else radius
        if not protected.is_empty:
            limit=min(limit,point.distance(protected)-gap)
        for neighbor in index.query(point,predicate="dwithin",distance=radius*target+maximum+gap):
            if neighbor!=position:
                limit=min(limit,point.distance(points[neighbor])-radii[neighbor]-gap)
        scale=max(1.0,min(target,math.floor(limit/radius*100+1e-6)/100))
        radii[position]=radius*scale
        tree.update(role_symbol_scale=scale,symbol_scale=scale)


def write_stem_schedule(path, trees, matrix):
    with Path(path).open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.writer(stream)
        writer.writerow(["CAD句柄","CAD X/m","CAD Y/m","邻接分区","场景","组团","种植形式","局部形式","树种","树种依据","叶性","秋色","图示季节",
                         "规格","规格宽度范围/m","设计冠幅/m","原CAD示意直径/m","图面角色","树圈倍率","图示等效冠幅/m","成图直径/px","树冠素材","季相原色替代","选择理由","规格依据","最近冠缘净距/m","相邻句柄",
                         "树影来源","原图层ID","光源角度/°","投影距离/px","大小/px","扩展/%","投影不透明度/%"])
        ppm=matrix[0][0]
        for row in trees:
            x,y=row["center"]
            shadow = row.get('native_shadow', {})
            modes = {'native_fx':'原生投影', 'source_pixels':'原像素', 'custom_fx':'自定义投影', 'generic':'合并投影'}
            writer.writerow([row["handle"],round((x-matrix[0][2])/ppm,3),round((y-matrix[1][2])/matrix[1][1],3),
                             row["design_zone"],row["planting_scene"],row["planting_group"],row["planting_form"],row["local_form"],row["species"],
                             row["species_origin"],row["leaf_habit"],{"gold":"秋黄","red":"秋红"}.get(row["seasonal_leaf"],""),row["foliage_season"],
                             row["stock_label"],"–".join(map(str,row["stock_range_m"])),row["crown_m"],round(2*row["cad_radius_px"]/ppm,3),
                             row["graphic_role"],row["symbol_scale"],round(row["crown_m"]*row["symbol_scale"],3),row["diameter"],
                             row["asset_id"],"是" if row.get("foliage_fallback") else "",row["planting_purpose"],row["species_basis"],row["near_gap_m"],row["near_handle"],
                             modes.get(row.get('shadow_mode')), row.get('source_layer_id'), shadow.get('angle'),
                             shadow.get('distance', {}).get('value'), shadow.get('size', {}).get('value'),
                             shadow.get('choke', {}).get('value'), round(shadow['opacity'] * 100, 3) if shadow else None])

"""Species and nursery grades, with separate planting-year and mature crown measurements in metres."""
import json
import math
from pathlib import Path

import numpy as np
import shapely


STOCK = Path(__file__).resolve().parents[1]/"references/planting-stock.json"
CLOSURE = {"dense":((.30,.70),(.70,1.)), "sparse":((.10,.40),(.40,.60)),
           "wooded_lawn":((.07,.20),(.10,.30))}


def positive(x):
    return type(x) in (int,float) and math.isfinite(x) and x>0


def dimension(data, key, preferred=None):
    raw=data.get(key)
    bounds=raw if isinstance(raw,list) else [raw,raw]
    if len(bounds)!=2 or not all(positive(x) for x in bounds) or bounds[0]>bounds[1]:
        raise ValueError(f"Invalid {key} on stock grade {data.get('label','')}")
    return min(bounds[1],max(bounds[0],preferred)) if preferred is not None else sum(bounds)/2


def apply_stock_review(settings, options, tiers, apportion):
    """Use the reviewed project palette, or the bundled nursery grades when the schedule is absent."""
    schedule = settings["stock_schedule"]
    species = settings["species"]
    if not isinstance(schedule, dict) or any(
        name not in species or species[name]["tier"] not in tiers or not isinstance(rows, list)
        or not rows or any(not isinstance(row, dict) for row in rows) for name, rows in schedule.items()
    ):
        raise ValueError("stock_schedule needs registered tree species and a list of grades for each")
    rows = [row for grades in schedule.values() for row in grades]
    has_project = any("ref" not in row for row in rows)
    if settings.get("tree_center_ids") is not None and not has_project and "stock_basis" not in options:
        raise ValueError("Check the CAD planting schedule before using shrub faces; set stock_basis to native if absent")
    basis = options.get("stock_basis", "project" if has_project else "native")
    settings["stock_basis"] = basis
    if basis == "native" and not has_project:
        return
    if basis != "project" or not rows or any("ref" in row for row in rows):
        raise ValueError("Resolve the CAD stock review: project needs its own rows, native uses bundled grades")

    counted = any("count" in row for row in rows)
    for row in rows:
        if not all(isinstance(row.get(k), str) and row[k].strip() for k in ("label", "source")):
            raise ValueError("A project grade needs its label and drawing/table row")
        dimension(row, "crown_m")
        dimension(row, "height_m")
        if counted and (type(row.get("count")) is not int or row["count"] < 0 or "weight" in row):
            raise ValueError("Use a nonnegative scope count on every project grade, or use weights")

    mix = settings["mix"]
    totals = []
    for tier in tiers:
        names = [name for name in schedule if species[name]["tier"] == tier]
        explicit = tier in options.get("mix", {})
        if explicit and set(mix[tier]).difference(names):
            raise ValueError(f"{tier}: selected species outside the project stock_schedule")
        if counted:
            amounts = {name: sum(row["count"] for row in schedule[name]) for name in names}
            positive_counts = {name: n for name, n in amounts.items() if n}
            total = sum(amounts.values())
            if explicit and total:
                requested = mix[tier]
                projected = apportion(total, requested.values()) if requested else []
                if {k:n for k,n in zip(requested, projected) if n} != positive_counts:
                    raise ValueError(f"{tier}: species mix conflicts with project grade counts")
            mix[tier] = positive_counts
            totals.append(total)
        elif not explicit:
            mix[tier] = {name: species[name]["weight"] or 1 for name in names}

    if counted:
        total = sum(totals)
        if settings.get("tree_count", total) != total or (
            "tier_ratio" in options and apportion(total, settings["tier_ratio"]) != totals
        ):
            raise ValueError("Tree count or tier ratio conflicts with project grade counts in this scope")
        settings["tree_count"] = total
        if total:
            settings["tier_ratio"] = totals
    else:
        ratios = [n if mix[t] else 0 for t, n in zip(tiers, settings["tier_ratio"])]
        if ("tier_ratio" in options and ratios != settings["tier_ratio"]) or not any(ratios):
            raise ValueError("Choose tiers represented in the project stock_schedule")
        settings["tier_ratio"] = ratios


def stock_lots(settings, counts, tiers, apportion):
    book=json.loads(STOCK.read_text("utf8")) if settings.get("stock_basis") != "project" else None
    schedule=settings["stock_schedule"]
    if not isinstance(schedule,dict) or any(k not in settings["species"] or settings["species"][k]["tier"]=="ground" for k in schedule):
        raise ValueError("stock_schedule must name registered woody species")
    result=[]
    for tier,total in zip(tiers,counts):
        if not total:
            continue
        mix=settings["mix"][tier]
        for name,n in zip(mix,apportion(total,list(mix.values()))):
            if not n:
                continue
            ref=settings["species"][name].get("stock_ref")
            rows=schedule.get(name,[{"ref":ref}] if ref and settings.get("stock_basis") != "project" else [])
            if not isinstance(rows,list) or not rows:
                raise ValueError(f"{name}: supply a stock_schedule with a sourced crown and height")
            lots=[]
            for row in rows:
                if not isinstance(row,dict):
                    raise ValueError(f"{name}: expected a stock grade object")
                grade_id=row.get("ref")
                if grade_id is not None:
                    g=book["grades"].get(grade_id) if book else None
                    if not g or g["species"]!=name or set(row)-{"ref","weight","mature_crown_m","mature_source"}:
                        raise ValueError(f"{name}: incorrect reference stock grade {grade_id}")
                    g={**g,**row,"source":f"{book['drawing']} / {book['table']} / {int(grade_id[2:])}",
                       "source_kind":"case","grade_id":grade_id}
                else:
                    if set(row)-{"label","source","crown_m","height_m","mature_crown_m","mature_source","weight","count"} or not all(
                            isinstance(row.get(k),str) and row[k].strip() for k in ("label","source")):
                        raise ValueError(f"{name}: project grade needs a label and identifiable source")
                    g=dict(row,source_kind="project",grade_id=row["label"])
                pref=settings.get("dimension_preferences",{}).get(tier,{})
                crown=dimension(g,"crown_m",pref.get("crown_m"))
                height=dimension(g,"height_m",pref.get("height_m"))
                mature=None
                if "mature_crown_m" in g:
                    mature=dimension(g,"mature_crown_m")
                    if not isinstance(g.get("mature_source"),str) or not g["mature_source"].strip():
                        raise ValueError(f"{name}: mature crown needs its own source")
                if settings["crown_stage"]=="mature" and mature is None:
                    raise ValueError(f"{name}: mature crown data required for the selected stage")
                weight=g.get("count",g.get("weight",1))
                if g.get("count") == 0:
                    continue
                if not positive(weight):
                    raise ValueError(f"{name}: stock weight must be positive")
                lots.append(dict(tier=tier,species=name,stock_grade=g["grade_id"],stock_label=g["label"],
                                 source=g["source"],source_kind=g["source_kind"],planting_crown_m=crown,
                                 planting_crown_spec_m=g["crown_m"],planting_height_m=height,
                                 mature_crown_m=mature,mature_source=g.get("mature_source"),
                                 crown_m=mature if settings["crown_stage"]=="mature" else crown,weight=weight))
            if len({g["stock_grade"] for g in lots})!=len(lots):
                raise ValueError(f"{name}: duplicate grade in stock_schedule")
            for g,n_grade in zip(lots,apportion(n,[g["weight"] for g in lots])):
                if n_grade:
                    result.append(dict(g,count=n_grade))
    return sorted(result,key=lambda g:(tiers.index(g["tier"]),-g["crown_m"]))


def canopy_checks(settings,beds,trees,fixed):
    """Apply the forest-closure table only to a project-designated stand and assessment period."""
    checks=[]
    tagged={k:v["canopy_class"] for k,v in settings["bed_layout"].items()
            if isinstance(v,dict) and "canopy_class" in v and k in beds}
    if not tagged:
        return checks
    all_trees=trees+fixed
    discs=shapely.buffer(shapely.points(np.array([t["center"] for t in all_trees]).reshape(-1,2)),
                         np.array([t["r"] for t in all_trees]),quad_segs=64)
    index=shapely.STRtree(discs)
    for key,kind in tagged.items():
        bed=beds[key]
        seen=index.query(bed,predicate="intersects")
        cover=shapely.union_all(discs[seen]).intersection(bed).area/bed.area
        bounds=CLOSURE[kind][settings["crown_stage"]=="mature"]
        status="pass" if bounds[0]<=cover<=bounds[1] else "fail"
        has_old=any(i>=len(trees) for i in seen)
        if has_old and settings["crown_stage"]=="mature":
            status="needs_data"
        checks.append(dict(bed=key,clause="GB 51192-2016 表7.1.5",canopy_class=kind,stage=settings["crown_stage"],
                           fraction=cover,interval=bounds,status=status))
    return checks

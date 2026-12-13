"""Resolve one source sheet and one CASE for the whole drawing at its print scale."""
import argparse
import json
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageStat

SKILL=Path(__file__).resolve().parents[1]
RULES=SKILL/"references/style-asset-cases.json"
BUNDLE=SKILL/"assets/plan-library"
INDEX=BUNDLE/"cases/index.json"

SITE_DEFAULTS={
    'watercolor-depth':'watercolor_handdrawn','soft-canopy':'urban_hardscape','muted-green-ivory':'pale_editorial',
    'olive-courtyard':'traditional_garden','woodland-pond':'terrain_narrative',
    'light-leaf-border':'editorial_collage','round-canopy-garden':'lush_realistic_park','fine-leaf-lawn':'urban_hardscape',
    'warm-canopy-court':'residential_gray_green','blue-lake-ripples':'waterfront_ecological','round-canopy-minimal':'flat_fresh_vector',
    'luminous-nightscape':'luminous-nightscape','cloudwater-park':'lush_realistic_park',
}


def drawing_profile(site):
    if site in SITE_DEFAULTS:
        return site
    return next((key for key,value in SITE_DEFAULTS.items() if site==value),site)


@lru_cache(maxsize=4)
def load(path):
    return json.loads(path.read_text("utf8"))


def select_case(profile,scale,case=None):
    rules=load(RULES)
    if profile not in rules["profiles"]:
        raise ValueError(f"Unknown drawing style {profile}")
    if scale is not None and (type(scale) not in (int,float) or not 0<scale<float("inf")):
        raise ValueError("Supply a positive finite print denominator")
    source_id=rules['profiles'][profile]
    sheet,chosen=source_id.split('/')
    if sheet in ('native','psd'):
        chosen='native' if sheet=='native' else 'reference'
    if case not in (None, chosen):
        raise ValueError(f'{profile} is locked to {source_id}; select another preset instead of overriding the column')
    original=next(row for row in load(RULES.with_name("style-profiles.json"))["profiles"] if row["id"]==profile)
    if original['source_id'] != source_id:
        raise ValueError('Profile differs from its registered board')
    if sheet in ('native','psd'):
        plants=original['plant_roles']
        small,large,warm=[plants[key] for key in ('small_crowns','large_crowns','accent_crowns')]
        selection=dict(profile=profile,scale=scale,id=source_id,case=chosen,sheet=None,name=original['name'],
                       small_crowns=small,large_crowns=large,accent_crowns=warm,allowed=list(dict.fromkeys(small+large+warm)),
                       roles={},profile_materials=original['material_roles'])
        if sheet=='psd':
            catalog=load(RULES.with_name(original['catalog']))
            selection.update(format='reference_psd',catalog=original['catalog'],catalog_sha256=original['catalog_sha256'],
                             source=catalog['source'],source_sha256=catalog['source_sha256'],preserve_orientation=True,
                             species_symbols=catalog['species_symbols'],ground_samples=catalog['ground_samples'],
                             roles={key:dict(tile=key) for key in catalog['materials']})
        return selection
    row=rules["sheets"][sheet][chosen]
    small=row.get("small",row.get("soft",row["base"]))
    warm=row.get("warm",[])
    if set(row["base"]+small+warm)!=set(row["single"]):
        raise ValueError(f"Single crown inventory and drawing roles differ for {sheet}/{chosen}")
    def ids(paths):
        return [f"TREE-{sheet}-{p}" for p in paths]
    rec=load(INDEX)["cases"][sheet+"/"+chosen]
    return dict(profile=profile,scale=scale,id=sheet+"/"+chosen,case=chosen,sheet=sheet,name=row["name"],
                small_crowns=ids(small),large_crowns=ids(row["base"]),
                accent_crowns=ids(warm),allowed=ids(row["single"]),roles=rec["roles"],
                source=rec["source"],source_sha256=rec["source_sha256"],preview=rec["preview"],
                profile_materials=original["material_roles"])


def crown_accents_for_size(selection, large):
    accents=selection.get("accent_crowns",[])
    role=selection.get("roles",{}).get("TREE-sharp" if large else "TREE-fuzzy")
    if role:
        members={f"TREE-{selection['sheet']}-" + "-".join(map(str,path)) for path in role["source_layers"]}
        return [key for key in accents if key in members]
    return accents


def cover_crown_variants(pools, preferred, variants):
    """Keep existing choices where possible and match missing variants to eligible slots."""
    assigned=list(preferred)
    representatives={}
    for slot,key in enumerate(assigned):
        representatives.setdefault(key,slot)

    def reserve(key, visited):
        candidates=[slot for slot,pool in enumerate(pools) if key in pool and slot not in visited]
        candidates.sort(key=lambda slot: representatives.get(assigned[slot])==slot)
        for slot in candidates:
            if slot in visited:
                continue
            visited.add(slot)
            previous=assigned[slot]
            if representatives.get(previous)!=slot or reserve(previous,visited):
                assigned[slot]=key
                representatives[key]=slot
                return True
        return False

    for key in variants:
        if key not in representatives:
            reserve(key,set())
    return assigned


def covered_tree_choices(trees, variants, field="style_asset_id"):
    groups={}
    keys=[]
    for tree in trees:
        identity=("species",tree["species"]) if tree.get("species") else ("tree",tree["handle"])
        key=identity,tuple(tree["crown_options"])
        keys.append(key)
        groups.setdefault(key,tree[field])
    chosen=cover_crown_variants([pool for _,pool in groups],groups.values(),variants)
    by_group=dict(zip(groups,chosen))
    return [by_group[key] for key in keys]


def ground_palette(selection, preset, separate=False):
    samples_path = RULES.with_name("style-palette-samples.json")
    if samples_path.is_file():
        samples = load(samples_path).get(selection["id"])
        if samples:
            sampled_colors, sources = samples["ground_separate" if separate else "ground"]
            return {key: sampled_colors.get(key) or preset[key] for key in ("planting_hex", "site_base_hex")}, sources
    colors={key:preset[key] for key in ("planting_hex","site_base_hex")}
    sources={}
    if selection.get('format')=='reference_psd':
        manifest=load(RULES.with_name(selection['catalog']))
        sample_root = SKILL.parent / manifest['directory']
        if not sample_root.is_dir() and selection["profile"] == "cloudwater-park":
            return {"planting_hex": "9EB659", "site_base_hex": "B4C781"}, sources
        for role,(key,left,top) in selection['ground_samples'].items():
            with Image.open(sample_root / manifest['materials'][key]['file']) as patch:
                colors[role]=bytes(patch.convert('RGB').getpixel((left,top))).hex().upper()
        return colors,sources
    for key,role in (("planting_hex","SHRUB"),("site_base_hex","LAWN")):
        if role=="LAWN" and role not in selection["roles"]:
            role="SHRUB"
        tile=selection["roles"].get(role,{}).get("tile")
        if tile:
            record=load(INDEX)["tiles"][tile]
            with Image.open(BUNDLE/record["file"]) as sample:
                x,y=sample.width//2,sample.height//2
                colors[key]=bytes(sample.getpixel((x,y))).hex().upper()
            left,top=record["bbox_px"][:2]
            sources[key]=dict(asset=tile,role=role,source_xy=[left+x,top+y])
    if separate and sources and colors["planting_hex"]==colors["site_base_hex"]:
        # Some CASE sheets supply one shrub swatch for both roles. Select two actual pixels
        # from that swatch so adjacent species can still be read at print scale.
        for key,quantile in (("planting_hex",.035),("site_base_hex",.965)):
            record=load(INDEX)["tiles"][sources[key]["asset"]]
            with Image.open(BUNDLE/record["file"]) as sample:
                pixels=np.asarray(sample.convert('RGB')).reshape(-1,3)
                order=np.argsort(pixels@[2126,7152,722],kind='stable')
                i=int(order[round(quantile*(len(order)-1))])
                colors[key]=bytes(pixels[i]).hex().upper()
                left,top=record["bbox_px"][:2]
                sources[key]["source_xy"]=[left+i%sample.width,top+i//sample.width]
    return colors,sources


def source_case_palette(selection):
    """Read palette anchors from the selected original CASE swatches."""
    samples_path = RULES.with_name("style-palette-samples.json")
    if samples_path.is_file():
        samples = load(samples_path).get(selection["id"])
        if samples:
            return tuple(samples["palette"])
    roles = selection.get("roles", {})
    aliases = {
        "site_base_hex": ("LAWN", "SHRUB"),
        "planting_hex": ("SHRUB", "LAWN"),
        "water_hex": ("WATER",),
        "paving_hex": ("PAVE-general",),
    }
    colors = {}
    sources = {}
    tiles = load(INDEX)["tiles"]
    for palette_role, source_roles in aliases.items():
        source_role = next((name for name in source_roles if roles.get(name, {}).get("tile")), None)
        if source_role is None:
            continue
        tile_id = roles[source_role]["tile"]
        record = tiles[tile_id]
        with Image.open(BUNDLE / record["file"]) as sample:
            sample = sample.convert("RGB")
            median = ImageStat.Stat(sample).median
            distance=np.abs(np.asarray(sample,dtype=np.int16)-np.asarray(median,dtype=np.int16)).sum(axis=2)
            row,column=divmod(int(distance.argmin()),sample.width)
            point=column,row
            colors[palette_role] = bytes(sample.getpixel(point)).hex().upper()
        left, top = record["bbox_px"][:2]
        sources[palette_role] = dict(asset=tile_id, role=source_role,
                                     source_xy=[left + point[0], top + point[1]])
    case = tiles[next(iter(sources.values()))["asset"]]["case"] if sources else selection["id"]
    preview = load(INDEX)["cases"][case]["preview"]
    with Image.open(SKILL.parent / preview) as image:
        image = image.convert("RGB")
        point = (0, 0)
        colors["paper_bg_hex"] = bytes(image.getpixel(point)).hex().upper()
    sources["paper_bg_hex"] = dict(asset=preview, role="paper", source_xy=list(point))
    return colors, sources


def bind_source_case_recipe(recipe, selection):
    """Replace generated style guidance with the selected CASE's actual assets and samples."""
    if recipe.get("preset_palette"):
        recipe["target_palette"] = dict(recipe["preset_palette"])
    else:
        recipe["preset_palette"] = dict(recipe.get("target_palette") or {})
    recipe["asset_case"] = selection["case"]
    recipe["asset_selection"] = selection
    if selection["case"] in ("native","reference"):
        recipe["material_roles"] = recipe["verified_material_bindings"] = selection["profile_materials"]
        recipe["plant_roles"] = recipe["plant_style_lock"] = {
            key: selection[key] for key in ("small_crowns", "large_crowns", "accent_crowns")
        }
        if selection['case']=='reference':
            recipe['source_case']={key:selection[key] for key in ('id','name','source','source_sha256')}
            recipe['aesthetic_system']['source_basis']='independent_park_psd'
        return recipe

    colors, sources = source_case_palette(selection)
    palette = dict(recipe.get("target_palette") or {})
    previous_aesthetic = recipe.get("aesthetic_system") or {}
    from aesthetic_system import PALETTE_ROLE_TO_RECIPE_KEY, matches_forbidden, parse_forbidden_colors
    constraints = previous_aesthetic.get("hard_constraints") or {}
    forbidden = parse_forbidden_colors(constraints.get("forbidden_colors"))
    preserve = {key for key, entry in palette.items()
                if isinstance(entry, dict) and entry.get("source") == "user_constraint"}
    preserve.update(PALETTE_ROLE_TO_RECIPE_KEY.get(role) for role in constraints.get("brand_colors", {}))
    for key, value in colors.items():
        if key in preserve or (forbidden and matches_forbidden(value, forbidden)):
            continue
        palette[key] = dict(active_hex=value, source="original_case_swatch", source_role=sources[key]["role"])

    case_roles = selection.get("roles", {})
    case_materials = {role: dict(material=spec["tile"], source=selection["source"],
                                 source_sha256=selection["source_sha256"])
                      for role, spec in case_roles.items() if spec.get("tile")}
    recipe.update(
        asset_case=selection["case"],
        asset_selection=selection,
        source_case={key: selection[key] for key in ("id", "name", "source", "source_sha256", "preview")},
        source_case_swatches=sources,
        target_palette=palette,
        material_roles={"source_case": case_materials, "native": selection["profile_materials"]},
        verified_material_bindings={"source_case": case_materials, "native": selection["profile_materials"]},
        plant_roles={key: selection[key] for key in ("small_crowns", "large_crowns", "accent_crowns")},
        plant_style_lock={key: selection[key] for key in ("small_crowns", "large_crowns", "accent_crowns")},
        prompt_cues=[f"直接使用 {selection['source']} 中 {selection['name']} 的原始树冠、色样和配套图面。",
                     "保留原板树冠像素、图层透明度与所选列提供的材质纹理。",
                     "没有 LAWN 时仅使用同一列的 SHRUB 作为草坪底纹。"],
        photoshop_steps=[f"按比例调用原始 CASE {selection['id']}，检查 {selection['source']} 的图层和对应材质样本。",
                         "保留原图色彩与树冠外观，按原 CAD 几何和项目标注位置排布。"],
    )
    axes = dict(recipe.get("axis_composition") or {})
    if axes.get("texture_mode") not in (None, "original_case"):
        axes["brush_medium"] = axes["texture_mode"]
    axes["texture_mode"] = "original_case"
    recipe["axis_composition"] = axes
    recipe["aesthetic_system"] = {
        **previous_aesthetic,
        "source_basis": "original_scale_case",
        "source_case": recipe["source_case"],
        "source_color_roles": [dict(role=key, hex=value,
                                     provenance="original_case_swatch",
                                     source_asset=sources[key]["asset"],
                                     source_role=sources[key]["role"],
                                     source_xy=sources[key]["source_xy"])
                               for key, value in colors.items()],
        "hard_constraints": previous_aesthetic.get("hard_constraints", {}),
        "accessible_typography": previous_aesthetic.get("accessible_typography", {}),
    }
    return recipe


def apply_case(training,selection):
    for key in ("small_crowns","large_crowns"):
        training[key]=selection[key]
    training["focal_crowns"]=[]  # The season resolver selects a warm member of this same case.
    training["asset_selection"]=selection
    if selection['profile']=='cloudwater-park':
        training.update(source_crown_appearance=True,defringe_crowns=False,original_case_turf=False,
                        focal_crowns=['PARK-FOCAL'],focal_tree_handles=training.get('focal_tree_handles',[]))
        bindings={'lawn':('PARK-GROUND-3',6),'shade':('PARK-GROUND-2',6),'planting':('PARK-GROUND-1',5),
                  'water':('PARK-WATER',24),'sand':('PARK-PATH',2.4),'stone':('PARK-PLAZA',10)}
        for rule in training.get('surfaces',[]):
            role=rule.get('palette_role')
            if role not in bindings or rule.get('role'):
                continue
            key,repeat=bindings[role]
            rule.update(asset=key,case_role=key,opacity=1.,display_repeat_m=repeat,straight_sample=role in ('sand','stone'))
            for field in ('tone','reference_sample','native_material_role','case_flat_fill','original_turf_tile'):
                rule.pop(field,None)
        return
    turf = load(INDEX)["cases"].get(selection["id"], {}).get("turf", {})
    training["original_case_turf"] = bool(turf)
    deep_map = training.get("case_turf_deep_fields") or {}
    dark_ids = set(deep_map.get(selection["id"]) or deep_map.get("default") or ())
    if turf and "deep_shade" in turf and dark_ids:
        surfaces = []
        for rule in training.get("surfaces", []):
            marked = [field for field in rule.get("ids", []) if field in dark_ids]
            if marked and rule.get("palette_role") in ("lawn", "shade"):
                regular = [field for field in rule["ids"] if field not in dark_ids]
                if regular:
                    surfaces.append(dict(rule, ids=regular))
                surfaces.append(dict(rule, ids=marked, name=rule["name"] + "重色", turf_variant="deep_shade"))
            else:
                surfaces.append(rule)
        training["surfaces"] = surfaces
    role_map={"lawn":"LAWN","shade":"LAWN","planting":"SHRUB","water":"WATER"}
    profiles = load(RULES.with_name("style-profiles.json"))
    catalog_path = (RULES.parent / profiles["material_catalog"]).resolve()
    if not catalog_path.is_file():
        catalog_path = RULES.with_name("material-eligibility.json")
    catalog = load(catalog_path)["materials"]
    usable_materials = {
        row["id"] for row in catalog if not row.get("avoid_for_large_fill")
    }
    vegetation=("vegetation","wetland_planting","vegetation_wash","vegetation_cutout","vegetation_night")
    paving=("primary_paving","stone_paving","paving_stone","paving_seamless","clean_paving",
            "paving_and_boardwalk","path_and_platform","paper_and_paving","paper_and_concrete","seamless_plaza","dark_paving")
    native_roles={"WATER":("water",),"LAWN":("lawn",*vegetation),
                  "SHRUB":("groundcover","planting",*vegetation,"lawn"),
                  "PAVE-general":paving,
                  "PAVE-feature":("accent_paving","secondary_paving",*paving)}
    for rule in training.get("surfaces",[]):
        rule.pop("original_turf_tile", None)
        turf_variant = rule.get("turf_variant", rule.get("palette_role"))
        if turf_variant in turf:
            swatch = turf[turf_variant]
            rule.update(asset=swatch["tile"], case_role=swatch["role"], original_turf_tile=turf_variant,
                        display_repeat_m=swatch["repeat_m"], opacity=float(swatch.get("opacity", 1.0)))
            for key in ("case_flat_fill", "native_material_role", "tone", "reference_sample"):
                rule.pop(key, None)
            continue
        if turf_variant == "shade" and "deep_shade" in turf and "shade_opacity" in turf["deep_shade"]:
            swatch = turf["deep_shade"]
            rule.update(asset=swatch["tile"], case_role=swatch["role"], original_turf_tile="shade",
                        display_repeat_m=swatch["repeat_m"], opacity=float(swatch["shade_opacity"]))
            for key in ("case_flat_fill", "native_material_role", "tone", "reference_sample"):
                rule.pop(key, None)
            continue
        if turf_variant == "shade" and "lawn" in turf:
            swatch = turf["lawn"]
            rule.update(asset=swatch["tile"], case_role=swatch["role"], original_turf_tile="lawn",
                        display_repeat_m=swatch["repeat_m"], opacity=float(swatch.get("opacity", 1.0)))
            for key in ("case_flat_fill", "native_material_role", "tone", "reference_sample"):
                rule.pop(key, None)
            continue
        role=rule.get("source_role") or role_map.get(rule.get("palette_role"))
        if role is None and rule.get("palette_role") in ("sand","stone") and not rule.get("role"):
            role="PAVE-general"
        if role is None:
            continue
        if role=='LAWN' and role not in selection['roles'] and 'SHRUB' in selection['roles']:
            role='SHRUB'
        rule.pop("case_role",None)
        rule.pop("case_flat_fill",None)
        rule.pop("native_material_role",None)
        asset=selection["roles"].get(role,{}).get("tile")
        if not asset:
            materials=selection["profile_materials"]
            for category in native_roles.get(role,()):
                options=[item for item in materials.get(category,()) if item in usable_materials]
                if options:
                    asset=rule.get("asset") if rule.get("asset") in options else options[0]
                    rule["native_material_role"]=category
                    break
        if asset:
            rule.update(asset=asset,case_role=role)
            if not rule.get("native_material_role"):
                rule["opacity"]=1.
                rule.pop("tone",None)
            rule.pop("reference_sample",None)
        elif rule.get("source_role"):
            raise ValueError(f"{selection['id']} has no surface sample for {role}")
        else:
            rule["case_flat_fill"]=True


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("profile")
    p.add_argument("--scale",type=float,required=True)
    p.add_argument("--case",choices=["one","two","three","native"])
    args=p.parse_args()
    print(json.dumps(select_case(args.profile,args.scale,args.case),ensure_ascii=False,indent=2))

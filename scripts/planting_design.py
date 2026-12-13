"""Metric planting proposals on reviewed board polygons. Coordinates in the output are sheet pixels."""
from __future__ import annotations

import json
import hashlib
import math
import re
from collections import defaultdict
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import Polygon, box
from ground_patterns import footprint, partition, pattern_number
from landscape_elements import GROUND_OBSTACLES
from planting_composition import CrownTargets, assign_ground_species, build_space, ground_masses, parts as polygons
from turtleback import BY_METHOD, NodedCurves, PROFILES, native_knots
from planting_stock import CLOSURE, apply_stock_review, canopy_checks, stock_lots
from style_asset_cases import BUNDLE, RULES, SITE_DEFAULTS, covered_tree_choices, crown_accents_for_size, drawing_profile, ground_palette, select_case


TIERS = ("high", "mid", "low")
SEASONS = ("spring", "summer", "autumn", "winter")
SEASON_NAMES = dict(zip(SEASONS, ("春", "夏", "秋", "冬")))
HARD_GROUPS = ("parking","paving","landscape","water_context","court_base","hardscape_paving",
               "walls","wall_tops","rocks","planter_rims",*GROUND_OBSTACLES)
PRESETS = Path(__file__).resolve().parents[1] / "references" / "planting-presets.json"


def number(value, name, minimum=0, maximum=math.inf):
    if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"Invalid {name}: {value!r}")
    return value


def tree_symbol_scale(settings, tree):
    if "role_symbol_scale" in tree:
        return tree["role_symbol_scale"]
    scale = settings.get("crown_display_scale", {})
    return scale.get("trees", {}).get(tree.get("handle"), scale.get("species", {}).get(tree.get("species"), 1.0))


def resolve_settings(options, project_style, recipe=None, *, profiles_path=PRESETS.with_name("style-profiles.json"),
                     inventory_path=None, scale=None):
    presets = json.loads(PRESETS.read_text("utf-8"))
    axis = (recipe or {}).get("axis_composition") or {}
    style = options.get("style", axis.get("site_domain") or axis.get("render_medium")
                        or (recipe or {}).get("style_id") or project_style)
    site=SITE_DEFAULTS.get(style,style)
    if site not in presets["styles"]:
        raise ValueError(f"Unknown planting style {style!r}")
    settings = dict(presets["styles"][site], style=style, seed=42, season="summer", cad_display="keep",
                    gap_m=0.6, setback_m=0.4, grove_scale_m=24, scene="auto", bed_layout={}, min_patch_m2=4.0,
                    ground_form="turtleback", arch_variant="auto", arch_rise=1.0, ground_pattern="auto",
                    stock_schedule={}, stock_basis=None, crown_stage="planting", asset_case=None,
                    tree_ground_species=None, tree_center_ids=None, crown_display_scale={},
                    tiers=presets["tiers"], species=presets["species"], cad_species={}, seasonal_bindings={})
    extra = set(options) - settings.keys() - {"beds", "exclude_ids", "tree_count", "mix"}
    if extra:
        raise ValueError(f"Unknown planting settings: {sorted(extra)}")
    settings.update({k: v for k, v in options.items() if k not in ("species", "tiers", "mix")})
    if settings["season"] not in SEASONS or settings["cad_display"] not in ("keep", "reference"):
        raise ValueError("Use spring/summer/autumn/winter and cad_display keep/reference")
    if settings["crown_stage"] not in ("planting","mature"):
        raise ValueError("Use crown_stage planting or mature")
    for key in ("seed", "tree_count"):
        if key in settings and (type(settings[key]) is not int or settings[key] < 0):
            raise ValueError(f"{key} must be a nonnegative integer")
    for key in ("ground_cover", "grove_strength"):
        number(settings[key], key, maximum=1)
    if settings["ground_form"] not in ("site","turtleback") or settings["arch_variant"] not in ("auto",*PROFILES):
        raise ValueError("Unknown ground_form or arch_variant")
    if number(settings["arch_rise"], "arch_rise") <= 0:
        raise ValueError("arch_rise must be positive")
    for key in ("trees_per_ha", "gap_m", "setback_m", "grove_scale_m","min_patch_m2"):
        number(settings[key], key)
    if not settings["grove_scale_m"] > 0:
        raise ValueError("grove_scale_m must be positive")
    ratios = settings["tier_ratio"]
    if not isinstance(ratios, list) or len(ratios) != 3 or sum(number(v, "tier_ratio") for v in ratios) <= 0:
        raise ValueError("tier_ratio needs three nonnegative weights in high, mid, low order")
    for key in ("beds", "exclude_ids", "tree_center_ids"):
        if key in settings and not (key == "tree_center_ids" and settings[key] is None):
            ids = settings[key]
            if not isinstance(ids, list) or not all(isinstance(v, str) and v for v in ids) or len(set(ids)) != len(ids):
                raise ValueError(f"{key} must be a list of unique object IDs")
    for tier, changes in options.get("tiers", {}).items():
        if tier not in TIERS or set(changes) - {"height_m", "crown_m"}:
            raise ValueError(f"Invalid tier settings for {tier}")
        for key, value in changes.items():
            if number(value, key) <= 0:
                raise ValueError(f"{tier}.{key} must be positive")
            settings["tiers"][tier][key] = value
    heights = [settings["tiers"][tier]["height_m"] for tier in TIERS]
    settings["dimension_preferences"]=options.get("tiers",{})
    if heights != sorted(heights, reverse=True):
        raise ValueError("Tier heights must descend from high to low")
    species = settings["species"]
    visual_style = drawing_profile(options.get("style", axis.get("render_medium") or style))
    legacy_outline = any(key in options for key in ("ground_form", "arch_variant", "arch_rise"))
    settings["ground_pattern"] = (None if legacy_outline and "ground_pattern" not in options else
                                  pattern_number(settings["ground_pattern"], SITE_DEFAULTS.get(visual_style,visual_style)))
    recipe_owner=axis.get("render_medium") or (recipe or {}).get("style_id") or axis.get("site_domain")
    if "style" in options and recipe_owner and options["style"]!=recipe_owner:
        raise ValueError(f"Planting style {options['style']} conflicts with the selected drawing style {recipe_owner}")
    profile_bytes = profiles_path.read_bytes()
    profile = next(p for p in json.loads(profile_bytes)["profiles"] if p["id"] == visual_style)
    roles = profile["plant_roles"]
    selection=select_case(visual_style,scale,settings["asset_case"] or (recipe or {}).get("asset_case"))
    swatches,ground_sources=ground_palette(selection,profile["render_preset"],separate=settings["ground_pattern"] is not None)
    palette = dict(profile=visual_style, name=profile["name"], source=str(profiles_path.resolve()),
                   source_sha256=hashlib.sha256(profile_bytes).hexdigest(), swatches=swatches,
                   profile_crowns=list(dict.fromkeys(roles["small_crowns"]+roles["large_crowns"]+roles["accent_crowns"])),
                   **{k: roles[k] for k in ("small_crowns","large_crowns","accent_crowns")})
    catalog=BUNDLE/"catalog.json"
    palette.update(asset_case=selection,ground_sources=ground_sources,profile_crowns=selection["allowed"],scale=scale,
                   case_rules_sha256=hashlib.sha256(RULES.read_bytes()).hexdigest(),
                   scale_catalog=str(catalog),scale_catalog_sha256=hashlib.sha256(catalog.read_bytes()).hexdigest(),
                   **{k:selection[k] for k in ("small_crowns","large_crowns","accent_crowns")})
    autumn = set()
    if inventory_path is not None:
        inventory_bytes = inventory_path.read_bytes()
        autumn = {r["id"] for r in json.loads(inventory_bytes)["assets"] if r.get("single_tree_usable") is True
                  and re.search(r"秋色|秋叶|autumn",r.get("visual_notes",""),re.I)}
        palette.update(inventory=str(inventory_path.resolve()), inventory_sha256=hashlib.sha256(inventory_bytes).hexdigest())
    palette["autumn_accents"] = [k for k in selection["accent_crowns"] if selection["sheet"] or k in autumn]
    settings["style_palette"] = palette
    for name, changes in options.get("species", {}).items():
        if not name.strip() or set(changes) - {"tier", "weight", "autumn_accent", "ground_role","stock_ref"}:
            raise ValueError(f"Invalid species settings for {name}")
        row = species.setdefault(name, {"weight": 1})
        row.update(changes)
        if row.get("tier") not in (*TIERS, "ground") or row.get("ground_role","planting_hex") not in swatches:
            raise ValueError(f"Invalid tier or ground color role for {name}")
        number(row["weight"], f"{name}.weight")
    allowed = palette_crowns(settings)
    for season, bindings in settings["seasonal_bindings"].items():
        if season not in SEASONS or not isinstance(bindings, dict):
            raise ValueError(f"Invalid season bindings for {season}")
        for name, ref in bindings.items():
            if name not in species or ref not in (swatches if species[name]["tier"]=="ground" else allowed):
                raise ValueError(f"{season}/{name} must use a registered planting role or crown from {visual_style}")
    mix = {tier: {k: v["weight"] for k, v in species.items() if v["tier"] == tier and v["weight"] > 0}
           for tier in (*TIERS, "ground")}
    for tier, weights in options.get("mix", {}).items():
        if tier not in mix or not isinstance(weights, dict):
            raise ValueError(f"Invalid species mix for {tier}")
        if any(name not in species or species[name]["tier"] != tier for name in weights):
            raise ValueError(f"Species mix does not match tier {tier}")
        mix[tier] = {k: v for k, v in weights.items() if number(v, f"{tier}.{k}") > 0}
    settings["mix"] = mix
    apply_stock_review(settings, options, TIERS, apportion)
    display = settings["crown_display_scale"]
    if not isinstance(display, dict) or set(display) - {"trees", "species"}:
        raise ValueError("crown_display_scale accepts trees and species")
    for group, factors in display.items():
        if not isinstance(factors, dict) or any(not isinstance(k, str) or not k.strip() for k in factors):
            raise ValueError(f"crown_display_scale.{group} needs named factors")
        if group == "species" and any(k not in species or species[k]["tier"] == "ground" for k in factors):
            raise ValueError("Use registered tree species in crown_display_scale")
        for factor in factors.values():
            if number(factor, "crown_display_scale") == 0:
                raise ValueError("crown_display_scale must be positive")
    selected = settings["tree_ground_species"]
    if selected is not None and (not isinstance(selected, list) or not selected or
                                 any(not isinstance(s, str) or s not in mix["ground"] for s in selected)):
        raise ValueError("tree_ground_species must list eligible species from mix.ground")
    return settings


def project_settings(options, cfg, brief, recipe):
    folder=Path(brief).resolve().parent
    options={"asset_case":cfg["training"].get("asset_case"),**options}
    source_reference=options.pop("use_project_tree_reference",False)
    retained_mix=options.pop("retained_mix",None)
    training = cfg["training"]
    profiles_path = folder / "style-profiles.json"
    library_root = training.get("library_root")
    project_inventory = (folder / library_root / "分析成果/植物素材/assets.json"
                         if library_root and training.get("asset_source") != "bundled" else None)
    settings=resolve_settings(options,training["profile"],recipe,
                              profiles_path=profiles_path if profiles_path.is_file() else PRESETS.with_name("style-profiles.json"),
                              inventory_path=project_inventory,
                              scale=cfg["scale"])
    settings["large_cad_radius_px"]=cfg["training"]["large_at_px"]/2
    settings["use_project_tree_reference"]=source_reference
    if retained_mix:
        settings["retained_mix"]=retained_mix
    # Only mapped hard-surface faces are exclusions. Other unselected fields can contain planting hatches.
    settings["hard_field_ids"]=sorted({key for rule in cfg["training"]["surfaces"] if "fields" in rule["groups"]
                                       and (rule.get("role") in ("stone_paving","wall_top","planter_rim")
                                            or rule.get("layout")=="water_reflective")
                                       for key in rule.get("ids",[])})
    return settings


def palette_crowns(settings):
    palette=settings["style_palette"]
    return set(palette["small_crowns"]+palette["large_crowns"]+palette["profile_crowns"])


def ring_shape(loops):
    shape = Polygon()
    for ring in loops:
        if len(ring) >= 3:
            shape = shape.symmetric_difference(shapely.make_valid(Polygon(ring)))
    return shapely.union_all(list(polygons(shape)))


def shape_loops(poly):
    return [list(ring.coords)[:-1] for ring in (poly.exterior, *poly.interiors)]


def board_geometry(layers, names):
    groups = {g["name"]: g["children"] for g in layers}
    return {k: groups[names[k]] for k in ("site", "fields", "planting", "extra","underlay","zones",*HARD_GROUPS)
            if k in names and names[k] in groups}


def eligible_beds(geom, settings, frame):
    """Clip reviewed beds to the surveyed site, map frame and semantic exclusions."""
    candidates = {}
    all_ids = set()
    for group, items in geom.items():
        for item in items:
            key = item["name"].split()[0]
            all_ids.add(key)
            if group in ("planting", "fields", "extra"):
                candidates[key] = item
    bed_ids = settings.get("beds", [i["name"].split()[0] for i in geom.get("planting", [])])
    excludes = set(settings.get("exclude_ids", []))
    unknown = (set(bed_ids) - candidates.keys()) | (excludes - all_ids)
    conflicts=set(bed_ids) & (excludes | set(settings.get("hard_field_ids",())))
    if unknown or conflicts:
        raise ValueError(f"Unknown or conflicting bed/exclusion IDs: {sorted(unknown | conflicts)}")
    site = [ring_shape(i["loops"]) for i in geom.get("site", []) if i["name"] != "有效用地外轮廓底色"]
    if not site:
        raise ValueError("Planting needs a registered site boundary")
    allowed = shapely.union_all(site).intersection(box(*frame))
    obstacles = []
    selected = set(bed_ids) | set(settings.get("tree_center_ids") or [])
    for group, items in geom.items():
        for item in items:
            key = item["name"].split()[0]
            if (key in excludes or group in HARD_GROUPS or (group=="fields" and key in settings.get("hard_field_ids",()))
                    or (group == "extra" and key not in selected)):
                obstacles.append(ring_shape(item["loops"]))
    allowed = allowed.difference(shapely.union_all(obstacles))
    beds = {k: ring_shape(candidates[k]["loops"]).intersection(allowed) for k in bed_ids}
    # Some CAD hatches overlap a reviewed face. Count their common area once, in the listed order.
    keys = list(beds)
    shapes = list(beds.values())
    index = shapely.STRtree(shapes)
    for i, (key, shape) in enumerate(zip(keys, shapes)):
        earlier = [shapes[j] for j in index.query(shape, predicate="intersects") if j < i]
        if earlier:
            beds[key] = shape.difference(shapely.union_all(earlier))
    return {k: v for k, v in beds.items() if v.area > 0}


def apportion(total, weights):
    """Largest remainders, preserving input order for ties."""
    weight_sum=sum(weights)
    if weight_sum <= 0:
        raise ValueError("A nonempty planting tier needs a positive species weight")
    quotas = [total * w / weight_sum for w in weights]
    result = [math.floor(v) for v in quotas]
    order = sorted(range(len(weights)), key=lambda i: result[i] - quotas[i])
    for i in order[:total - sum(result)]:
        result[i] += 1
    return result


class CrownGrid:
    def __init__(self, max_radius, gap):
        self.cell = 2 * max_radius + gap
        self.gap = gap
        self.cells = defaultdict(list)
        self.checks = 0

    def key(self, x, y):
        return math.floor(x / self.cell), math.floor(y / self.cell)

    def add(self, x, y, r):
        self.cells[self.key(x, y)].append((x, y, r))

    def remove(self,x,y,r):
        self.cells[self.key(x,y)].remove((x,y,r))

    def fits(self, x, y, r):
        col, row = self.key(x, y)
        for i in range(col - 1, col + 2):
            for j in range(row - 1, row + 2):
                for cx, cy, cr in self.cells.get((i, j), ()):
                    self.checks += 1
                    if (x-cx)**2 + (y-cy)**2 < (r+cr+self.gap)**2:
                        return False
        return True


def sample_triangles(spaces, inset, center_domains=None):
    triangles, owners, safe = [], [], []
    for i, space in enumerate(spaces):
        # Circumscribe the GEOS arc approximation even at a re-entrant corner.
        domain = space.polygon if space.crown_domain is None else space.crown_domain
        inner = domain.buffer(-inset / math.cos(math.pi/64), quad_segs=16)
        if space.crown_domain is not None:
            inner = inner.intersection(space.polygon)
        if center_domains is not None:
            inner = inner.intersection(center_domains.get(space.bed, Polygon()))
        safe.append(inner)
        for poly in polygons(inner):
            parts = shapely.get_parts(shapely.constrained_delaunay_triangles(poly))
            triangles.extend(parts)
            owners.extend([i] * len(parts))
    if not triangles:
        return None
    points = shapely.get_coordinates(triangles).reshape(-1, 4, 2)[:, :3]
    areas = np.cumsum(shapely.area(triangles))
    return points, areas, np.asarray(owners), np.asarray(safe,dtype=object)


def place_tier(tier, wanted, spaces, settings, scale, grid, rng, phases=None, preferred_groups=None, center_domains=None):
    if not wanted:
        return [], 0
    if isinstance(spaces,dict):
        # The real-scale CAD designer passes a bed map and the dimensions of a single taxon.
        beds=spaces
        dims=settings["tiers"]
        settings=dict(settings,tiers={k:dims.get(k,dims[tier]) for k in TIERS},gap_m=grid.gap/scale)
        space_rng=np.random.default_rng(np.asarray(phases,dtype='<f8').view('<u4')) if phases is not None else rng
        area=sum(p.area for p in beds.values())
        spaces=[build_space(key,poly,"auto",None,wanted*poly.area/area,settings,scale,space_rng)
                for key,shape in beds.items() for poly in polygons(shape)]
    radius = settings["tiers"][tier]["crown_m"] * scale / 2
    inset = radius + settings["setback_m"] * scale
    sampler = sample_triangles(spaces, inset, center_domains)
    accepted, tested = [], 0
    targets=CrownTargets(spaces,tier,settings,scale)
    strength=settings["grove_strength"]
    limit = max(512, wanted * 64)
    while sampler is not None and len(accepted) < wanted and tested < limit:
        size = min(32768, max(64, (wanted-len(accepted))*5), limit-tested)
        vertices, cumulative, owners, safe = sampler
        idx = np.searchsorted(cumulative, rng.random(size)*cumulative[-1], side="right")
        tri = vertices[idx]
        u, v = rng.random((2, size))
        u = np.sqrt(u)
        xy = (1-u[:, None])*tri[:, 0] + (u*(1-v))[:, None]*tri[:, 1] + (u*v)[:, None]*tri[:, 2]
        owner = owners[idx]
        distances,group_ids=targets.nearest(xy,owner)
        scores=strength*np.exp(-.5*(distances/max(radius,scale))**2)+(1-strength)*rng.random(size)
        if tested==0 and strength>0:
            inside=shapely.contains_xy(safe[targets.owners],targets.ideal[:,0],targets.ideal[:,1])
            xy=np.vstack((xy,targets.ideal[inside]))
            owner=np.r_[owner,targets.owners[inside]]
            group_ids=np.r_[group_ids,np.asarray(targets.ids)[inside]]
            scores=np.r_[scores,strength+(1-strength)*rng.random(np.count_nonzero(inside))]
        tested += len(xy)
        order=np.argsort(-scores,kind="stable")
        if strength>0:
            # Give separate groves a principal or companion before filling a second slot in one grove.
            visits=defaultdict(int)
            rank=[]
            for k in order:
                g=group_ids[k]
                rank.append(visits[g])
                visits[g]+=1
            order=order[np.argsort(rank,kind="stable")]
            if preferred_groups is not None:
                # Keep species runs together across neighboring principal/companion positions.
                preferred=np.isin(group_ids[order],preferred_groups)
                order=np.r_[order[preferred],order[~preferred]]
        for k in order:
            cx, cy = xy[k].tolist()
            if grid.fits(cx, cy, radius):
                grid.add(cx, cy, radius)
                accepted.append(dict(tier=tier, bed=spaces[owner[k]].bed, grove=int(group_ids[k])+1, center=[cx, cy], r=radius,
                                     height_m=settings["tiers"][tier]["height_m"]))
                if len(accepted) == wanted:
                    break
    if len(accepted) != wanted:
        raise ValueError(f"Planting capacity in {tier}: placed {len(accepted)} of {wanted} at the requested "
                         "crown/gap/setback. Reduce count or crown size, or add eligible beds.")
    return accepted, tested


def planting_spaces(geom,beds,settings,count,scale,rng):
    scenes=json.loads(PRESETS.with_name("zhejiang-planting-scenes.json").read_text("utf-8"))["scenes"]
    options=settings["bed_layout"]
    if not isinstance(options,dict) or set(options)-set(settings.get("beds",beds)):
        raise ValueError("bed_layout must refer to selected planting beds")
    if any(isinstance(v,dict) and "canopy_class" in v and k not in beds for k,v in options.items()):
        raise ValueError("A designated canopy assessment area has no eligible ground after clipping")
    references={i["name"].split()[0]:i for items in geom.values() for i in items if "loops" in i}
    routes=[(i["name"].split()[0],ring_shape(i["loops"])) for group in ("parking","paving") for i in geom.get(group,[])]
    route_index=shapely.STRtree([p for _,p in routes])
    total=sum(p.area for p in beds.values())
    spaces=[]
    ledger=[]
    for bed,shape in beds.items():
        spec=options.get(bed,{})
        if isinstance(spec,str):
            spec={"scene":spec}
        if not isinstance(spec,dict) or set(spec)-{"scene","frontage_id","arch_variant","canopy_class"}:
            raise ValueError(f"Invalid bed layout for {bed}")
        if "canopy_class" in spec and spec["canopy_class"] not in CLOSURE:
            raise ValueError(f"Unknown canopy_class on {bed}")
        scene=spec.get("scene",settings["scene"])
        if scene!="auto" and scene not in scenes:
            raise ValueError(f"Unknown planting scene {scene!r}")
        method=scenes[scene]["method"] if scene!="auto" else "auto"
        explicit=spec.get("frontage_id")
        if explicit and explicit not in references:
            raise ValueError(f"Unknown frontage {explicit} for {bed}")
        variant=spec.get("arch_variant",settings["arch_variant"])
        if variant not in ("auto",*PROFILES):
            raise ValueError(f"Unknown arch_variant {variant!r} for {bed}")
        for poly in sorted(polygons(shape),key=lambda p:(-p.area,*p.bounds)):
            frontage=explicit
            guide=None
            if explicit:
                guide=ring_shape(references[explicit]["loops"])
            elif routes:
                frontage,guide=routes[route_index.nearest(poly.representative_point())]
            space=build_space(bed,poly,method,guide,count*poly.area/total,settings,scale,rng,variant)
            spaces.append(space)
            for position,tangent,normal,sign in space.stations:
                ledger.append(dict(id=len(ledger)+1,bed=bed,scene=scene,method=space.method,frontage_id=frontage,
                                   arch_variant=(BY_METHOD[space.method] if variant=="auto" else variant) if space.arches else None,
                                   center=position.tolist(),tangent=tangent.tolist(),toward_front=normal.tolist()))
    return spaces,ledger


def ground_patches(spaces,settings,scale):
    weights=settings["mix"]["ground"]
    if settings["ground_cover"] and not weights:
        raise ValueError("Positive ground_cover needs a ground species mix")
    minimum=settings["min_patch_m2"]*scale**2
    fraction = settings["ground_cover"]
    number = settings.get("ground_pattern")
    if not fraction:
        return []
    if number is None:
        masses = ground_masses(spaces, fraction, minimum)
        assignments = assign_ground_species(masses, weights, minimum)
    else:
        assignments = []
        areas = sum(space.polygon.area for space in spaces)
        eligible = [space for space in spaces if space.polygon.area*fraction >= minimum]
        available = sum(space.polygon.area for space in eligible)
        if available < fraction*areas:
            eligible, available = spaces, areas
        coverage = fraction*areas/available
        for space in eligible:
            edges = space.curve_edges
            tolerance = min(.0015*scale, .01)
            mass = footprint(space.polygon, coverage, space.axis, space.front, number, tolerance, edges)
            faces = partition(mass, list(weights.items()), space.axis, space.front, number, tolerance, edges, minimum,
                              frontage=space.polygon)
            assignments.extend((space, name, piece) for name, piece in faces)
    rings_by_space = defaultdict(list)
    for space, _, part in assignments:
        if space.curve_edges:
            rings_by_space[id(space)].extend((part.exterior, *part.interiors))
    curves_by_space = {id(space): NodedCurves(space.curve_edges, rings_by_space[id(space)])
                       for space in spaces if id(space) in rings_by_space}
    result=[]
    for i,(space,name,piece) in enumerate(assignments,1):
        row=dict(name=f"G{i:05} {name} · {space.bed}",species=name,bed=space.bed,
                 loops=shape_loops(piece),area_m2=piece.area/scale**2)
        if space.curve_edges:
            row["bezier_loops"]=[native_knots(ring,curves_by_space[id(space)]) for ring in (piece.exterior,*piece.interiors)]
        if number is not None:
            row["ground_pattern"] = number
        result.append(row)
    return result


def balance_canopy(settings,beds,spaces,trees,fixed,scale,grid,rng,center_domains=None):
    """Relocate existing proposals where a declared forest type requires a different projected canopy area."""
    checks=canopy_checks(settings,beds,trees,fixed)
    if not any(c["status"]=="fail" for c in checks):
        return checks
    group_offset=0
    subspaces=defaultdict(list)
    group_ids=defaultdict(list)
    for space in spaces:
        subspaces[space.bed].append(space)
        group_ids[space.bed].extend(range(group_offset+1,group_offset+len(space.stations)+1))
        group_offset+=len(space.stations)
    for _ in range(len(trees)):
        by_bed={c["bed"]:c for c in checks}
        shortage={k for k,c in by_bed.items() if c["status"]=="fail" and c["fraction"]<c["interval"][0]}
        excess={k for k,c in by_bed.items() if c["status"]=="fail" and c["fraction"]>c["interval"][1]}
        if not shortage and not excess:
            return checks
        destinations=shortage or (set(beds)-excess)
        candidates=[]
        for i,t in enumerate(trees):
            source=t["bed"]
            if source in shortage or (excess and source not in excess):
                continue
            area=math.pi*t["r"]**2
            if source in by_bed and by_bed[source]["fraction"]-area/beds[source].area<by_bed[source]["interval"][0]:
                continue
            for dest in sorted(destinations-{source}):
                if dest in by_bed and by_bed[dest]["fraction"]+area/beds[dest].area>by_bed[dest]["interval"][1]:
                    continue
                cost=shapely.Point(t["center"]).distance(beds[dest])/max(t["r"],scale)
                candidates.append((cost,i,dest))
        for _,i,dest in sorted(candidates):
            tree=trees[i]
            tier=tree["tier"]
            dims={**settings["tiers"],tier:dict(crown_m=tree["crown_m"],height_m=tree["height_m"])}
            try:
                rows,_=place_tier(tier,1,subspaces[dest],dict(settings,tiers=dims),scale,grid,rng,
                                  center_domains=center_domains)
            except ValueError as exc:
                if "Planting capacity" not in str(exc):
                    raise
                continue
            grid.remove(*tree["center"],tree["r"])
            point=rows[0]
            tree.update(center=point["center"],bed=dest,grove=group_ids[dest][point["grove"]-1])
            break
        else:
            break
        checks=canopy_checks(settings,beds,trees,fixed)
    if any(c["status"]=="fail" for c in checks):
        failed=[(c["bed"],round(c["fraction"],4),c["interval"]) for c in checks if c["status"]=="fail"]
        raise ValueError(f"GB 51192-2016 表7.1.5: requested stock and site could not meet canopy closure {failed}")
    return checks


def set_season(plan, season):
    if season not in SEASONS:
        raise ValueError(f"Unknown season {season}")
    plan["settings"]["season"] = season
    settings = plan["settings"]
    species = settings["species"]
    palette = settings["style_palette"]
    explicit = settings["seasonal_bindings"].get(season,{})
    case = palette.get("asset_case",{})
    legend = case.get("roles",{})
    sized_symbols = "TREE-big" in legend and "TREE-small" in legend
    seasonal = {}
    for size in ("large_crowns","small_crowns"):
        eligible = crown_accents_for_size(case,size=="large_crowns")
        warm = [key for key in palette["autumn_accents"] if key in eligible]
        seasonal[size] = warm or palette[size]
    for row in plan["trees"]:
        row["symbol_scale"] = tree_symbol_scale(settings, row)
        large = row["r"]>=plan["large_cad_radius_px"] if sized_symbols else row["tier"]=="high"
        size = "large_crowns" if large else "small_crowns"
        roles = seasonal[size] if season=="autumn" and row.get("focal") else palette[size]
        motif=int.from_bytes(hashlib.sha256(row["species"].encode()).digest()[:4],"big")
        row["style_asset_id"] = explicit.get(row["species"],roles[motif%len(roles)])
        if case.get("sheet") or case.get("case")=="native":
            row["crown_options"] = [explicit[row["species"]]] if row["species"] in explicit else roles
    if case.get("sheet") or case.get("case")=="native":
        for tree,key in zip(plan["trees"],covered_tree_choices(plan["trees"],case["allowed"])):
            tree["style_asset_id"] = key
    for row in plan["ground"]:
        row["color_role"] = explicit.get(row["species"],species[row["species"]].get("ground_role","planting_hex"))
        row["color"] = palette["swatches"][row["color_role"]]


def visible_crowns(plan, cad_trees):
    settings = plan["settings"]
    fixed = cad_trees if settings["cad_display"] == "keep" else []
    palette = settings["style_palette"]
    case = palette.get("asset_case",{})
    bindings = settings["seasonal_bindings"].get(settings["season"],{})
    preset = case.get("sheet") or case.get("case")=="native"
    if preset and any("crown_options" not in tree for tree in plan["trees"]):
        set_season(plan,settings["season"])
    for tree in fixed:
        name = settings["cad_species"].get(tree["handle"],tree.get("species"))
        if name:
            tree["species"] = name
        tree["symbol_scale"] = tree_symbol_scale(settings, tree)
        key = "large_crowns" if tree["r"] >= plan["large_cad_radius_px"] else "small_crowns"
        choices = palette[key]
        motif=int.from_bytes(hashlib.sha256(name.encode()).digest()[:4],"big") if name else int(tree["handle"],16)
        tree["style_asset_id"] = bindings.get(name, choices[motif%len(choices)])
        if preset:
            tree["crown_options"] = [bindings[name]] if name in bindings else choices
    visible = fixed + plan["trees"]
    if fixed and preset:
        for tree,key in zip(visible,covered_tree_choices(visible,case["allowed"])):
            tree["style_asset_id"] = key
    return visible


def design_planting(geom, cad_trees, frame, scale, settings):
    beds = eligible_beds(geom, settings, frame)
    area = sum(shape.area for shape in beds.values())/scale**2
    count = settings.get("tree_count", math.floor(area*settings["trees_per_ha"]/10000 + .5))
    if not beds and (count or settings["ground_cover"] or settings["trees_per_ha"] and "tree_count" not in settings):
        raise ValueError("No eligible planting area after clipping. Specify reviewed bed IDs and check exclusions.")
    counts = apportion(count, settings["tier_ratio"])
    dims = settings["tiers"]
    lots=stock_lots(settings,counts,TIERS,apportion)
    if sum(g["count"]*math.pi*(g["crown_m"]/2)**2 for g in lots)>area:
        raise ValueError(f"Planting capacity: {count} crown footprints exceed {area:.1f} m² of eligible beds")
    palette = settings["species"]
    known = {t["handle"] for t in cad_trees}
    for handle, name in settings["cad_species"].items():
        if handle not in known or name not in palette or palette[name]["tier"] == "ground":
            raise ValueError(f"Invalid CAD species assignment {handle} / {name}")
    fixed = cad_trees if settings["cad_display"] == "keep" else []
    largest = max([g["crown_m"]*scale/2 for g in lots]+[t["r"] for t in fixed],default=scale)
    grid = CrownGrid(largest, settings["gap_m"]*scale)
    for tree in fixed:
        grid.add(*tree["center"], tree["r"])
    layout_rng, species_rng, space_rng = [np.random.default_rng(s) for s in np.random.SeedSequence(settings["seed"]).spawn(3)]
    structure_dims={tier:dict(dims[tier]) for tier in TIERS}
    for tier in TIERS:
        active=[g["crown_m"] for g in lots if g["tier"]==tier]
        if active:
            structure_dims[tier]["crown_m"]=max(active)
    structure=dict(settings,tiers=structure_dims)
    spaces,groves=planting_spaces(geom,beds,structure,count,scale,space_rng)
    ground = ground_patches(spaces,settings,scale)
    selected = settings.get("tree_ground_species")
    center_domains = None
    if selected is not None:
        by_bed = defaultdict(list)
        for row in ground:
            if row["species"] in selected:
                by_bed[row["bed"]].append(ring_shape(row["loops"]))
        center_domains = {k: shapely.union_all(v) for k,v in by_bed.items()}
    center_ids = settings.get("tree_center_ids")
    if center_ids is not None:
        wanted = set(center_ids)
        shrub_faces = {key: ring_shape(item["loops"]) for group in ("planting", "fields", "extra")
                       for item in geom.get(group, []) if (key := item["name"].split()[0]) in wanted}
        if missing := wanted.difference(shrub_faces):
            raise ValueError(f"Unknown tree_center_ids: {sorted(missing)}")
        mask = shapely.union_all(list(shrub_faces.values()))
        centers = {key: part for key, bed in beds.items() if (part := bed.intersection(mask)).area > 0}
        if not centers and count:
            raise ValueError("Planting capacity: no shrub area inside the eligible beds")
        layout = {k: v for k, v in structure["bed_layout"].items() if k in centers}
        spaces, groves = planting_spaces(geom, centers, dict(structure, bed_layout=layout), count, scale, space_rng)
        for space in spaces:
            space.crown_domain = beds[space.bed]
    trees, samples = [], 0
    for tier in TIERS:
        active=[g for g in lots if g["tier"]==tier]
        if not active:
            continue
        groups=species_rng.permutation(len(groves))
        offset=0
        for g,num_groups in zip(active,apportion(len(groups),[g["count"] for g in active])):
            preferences=groups[offset:offset+num_groups]
            offset+=num_groups
            dimensions={**structure_dims,tier:dict(crown_m=g["crown_m"],height_m=g["planting_height_m"])}
            placed,tested=place_tier(tier,g["count"],spaces,dict(settings,tiers=dimensions),scale,grid,layout_rng,
                                     preferred_groups=preferences,center_domains=center_domains)
            for tree in placed:
                tree.update(species=g["species"],stock_grade=g["stock_grade"],crown_m=g["crown_m"])
            trees.extend(placed)
            samples+=tested
    closure=balance_canopy(structure,beds,spaces,trees,fixed,scale,grid,layout_rng,center_domains)
    focal_beds=set()
    for i, row in enumerate(trees, 1):
        row.update(handle=f"P{i:06}", motif_index=i)
        if row["bed"] not in focal_beds and palette[row["species"]].get("autumn_accent"):
            row["focal"]=True
            focal_beds.add(row["bed"])
    unknown_scales = set(settings.get("crown_display_scale", {}).get("trees", {})) - known - {t["handle"] for t in trees}
    if unknown_scales:
        raise ValueError(f"Unknown tree handles in crown_display_scale: {sorted(unknown_scales)}")
    plan = dict(settings=settings.copy(), trees=trees, ground=ground, groves=groves, stock_lots=lots,
                canopy_checks=closure,bed_area_m2=area,
                large_cad_radius_px=settings.get("large_cad_radius_px",dims["high"]["crown_m"]*scale/2),
                beds={k: v.area/scale**2 for k, v in beds.items()}, tier_counts=dict(zip(TIERS, counts)),
                ground_area_m2=sum(p["area_m2"] for p in ground), cad_count=len(cad_trees),
                visible_cad_count=len(fixed), visible_tree_count=len(fixed)+count,
                candidates=samples, neighbor_checks=grid.checks)
    set_season(plan, settings["season"])
    if selected is not None:
        from ground_relations import tree_ground
        faces = {row["name"].split()[0]: ring_shape(row["loops"]) for row in ground}
        plan["tree_ground"] = tree_ground(faces, ((t["handle"],t["center"],t["r"]) for t in fixed+trees), scale)
    if center_ids is not None:
        from ground_relations import tree_ground
        plan["tree_center_faces"] = tree_ground(shrub_faces, ((t["handle"], t["center"], t["r"]) for t in trees), scale)
    return plan


def assign_retained_species(settings, fields, cad_trees, planters, ppm):
    """Design species at surveyed coordinates. Retain their measured crown, independent of new stock grades."""
    rule=settings['retained_mix']
    field_mix={key:row for row in rule['zones'] for key in row['beds']}
    areas=[(item['name'].split()[0],ring_shape(item['loops'])) for item in fields if item['name'].split()[0] in field_mix]
    if not areas:
        raise ValueError('Retained planting needs registered landscape fields')
    pits={row['tree'] for row in planters}
    for tree in cad_trees:
        center=shapely.Point(tree['center'])
        key,_=min(areas,key=lambda pair:(pair[1].distance(center),pair[0]))
        zone=field_mix[key]
        name=zone['large'] if tree['r']*2/ppm>=rule['large_diameter_m'] else zone['regular']
        if tree['handle'] in pits:
            name=rule['pit_species']
        settings['cad_species'].setdefault(tree['handle'],name)
        tree['design_zone']=key
        tree['species_basis']='原位方案配置'

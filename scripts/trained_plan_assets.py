"""Resolve the reviewed project references and render from catalogued source pixels."""
import hashlib
import json
import math
import os
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter
from board_style import surface_selection
from crown_sources import read_source_layers
from style_asset_cases import INDEX, select_case

PLAN_LIBRARY = Path(__file__).resolve().parents[1] / 'assets' / 'plan-library'
PRESET_ASSET_CATALOG = PLAN_LIBRARY / "preset-assets.json"
TEXTURE_GROUPS = {'stone_paving': {'paving', 'landscape', 'extra', 'fields', 'hardscape_paving'},
                  'wall_top': {'wall_tops'}, 'planter_rim': {'planter_rims'}}


def scale_crowns(profile, scale):
    """Select reviewed single crowns from the source sheets at the requested print scale."""
    return list(select_case(profile,scale)["small_crowns"])


def validate_texture_use(rule, material):
    if 'roles' in material:
        role = rule.get('role')
        if role not in material['roles'] or not set(rule['groups']) <= TEXTURE_GROUPS.get(role, set()):
            raise ValueError(f"Texture {material['id']} does not support the selected plan role and groups: {rule['name']}")


def file_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def read(path):
    return json.loads(Path(path).read_text('utf-8-sig'))


def uses_bundled_assets(training):
    source = training.get("asset_source", "project" if training.get("library_root") else "bundled")
    if source not in ("bundled", "project") or (source == "project" and not training.get("library_root")):
        raise ValueError("Use bundled assets or specify training.library_root for project assets")
    return source == "bundled"


def resolve_bundled_library(spec, style_ids):
    catalog = read(PRESET_ASSET_CATALOG)
    catalog_digest = file_hash(PRESET_ASSET_CATALOG)
    selection = spec.get("asset_selection") or select_case(spec["profile"], None)
    profile = selection["profile"]
    preset = catalog["presets"][profile]
    if preset["case"] != selection["id"]:
        raise ValueError("Project reference assets require training.library_root and asset_source=project")
    tree_ids = set(spec["small_crowns"] + spec["large_crowns"] + (spec.get("focal_crowns") or [])) | set(style_ids)
    missing = tree_ids - set(preset["crowns"])
    if missing:
        raise ValueError("Crowns outside the bundled preset: " + ", ".join(sorted(missing)))

    def cutout(key):
        record = catalog["crowns"][key]
        return dict(record, file=str(PLAN_LIBRARY / record["file"]), source_kind="bundled_cutout")

    crowns = {key: cutout(key) for key in sorted(tree_ids)}
    if any(not crown["single_tree_usable"] for crown in crowns.values()):
        raise ValueError("Bundled crown inventory contains a non-tree motif")
    branches = {key: cutout(key) for key in preset["branches"]}
    read_source_layers(crowns.values(), case=selection['id'])
    read_source_layers(branches.values())
    materials = {
        key: dict(catalog["materials"][key], path=str(PLAN_LIBRARY / catalog["materials"][key]["file"]))
        for key in preset["materials"]
    }
    surfaces = [rule for rule in spec["surfaces"] if not rule.get("case_flat_fill")]
    selected = verified_materials(materials, surfaces, extra=preset["materials"] if profile == "cloudwater-park" else ())
    if selection.get("format") == "reference_psd":
        selection["catalog_file"] = str(PLAN_LIBRARY.parents[1] / "references" / selection["catalog"])
        catalog_text = Path(selection['catalog_file']).read_text('utf8')
        if hashlib.sha256(catalog_text.encode('utf8')).hexdigest() != selection['catalog_sha256']:
            raise ValueError('Reference material catalog changed')
        samples = json.loads(catalog_text)['materials']
    else:
        samples = read(INDEX)['tiles']
    for key, material in selected.items():
        if key in samples:
            sample = samples[key]
            if (sample['case'] != selection['id'] or sample['sha256'] != material['sha256'] or
                    sample['category'] != material['category'] or sample['bbox_px'] != material['bbox_px']):
                raise ValueError('Cross-case or changed material sample: ' + key)
            material['case'] = sample['case']

    return dict(profile=profile, profile_name=preset["name"], references=[], crowns=crowns, materials=selected,
                understory={}, branch_art=branches, asset_selection=selection, render_recipe=spec["surfaces"],
                bundled_assets={"file": str(PRESET_ASSET_CATALOG), "sha256": catalog_digest},
                guardrail_checks=dict(single_tree_crowns_verified=True, checked_crown_count=len(crowns),
                                     checked_material_count=len(selected), large_fill_seam_guard_verified=True),
                rights=catalog["license"])


def verified_materials(materials, surfaces, extra=()):
    for rule in surfaces:
        if "material_path" in rule:
            identifier = rule["asset"]
            digest = rule["asset_key"].removeprefix("sha256:")
            materials[identifier] = dict(id=identifier, path=rule["material_path"], sha256=digest)
    required = {rule["asset"] for rule in surfaces} | set(extra)
    missing = required - materials.keys()
    if missing:
        raise ValueError("No registered textures for: " + ", ".join(sorted(missing)))
    selected = {key: materials[key] for key in sorted(required)}
    for material in selected.values():
        if file_hash(material["path"]) != material["sha256"]:
            raise ValueError("Material source changed: " + material["id"])
    for rule in surfaces:
        material = selected[rule["asset"]]
        validate_texture_use(rule, material)
        if material.get("avoid_for_large_fill") and not rule.get("allow_flagged_material", False):
            raise ValueError(f"Material {material['id']} flagged avoid_for_large_fill: {rule['name']}")
    return selected


def resolve_library(brief_file, cfg, style_ids=()):
    if uses_bundled_assets(cfg["training"]):
        return resolve_bundled_library(cfg["training"], style_ids)
    spec=cfg['training'];root=(brief_file.parent/spec['library_root']).resolve()
    quality={r['key']:r for r in read(root/spec['quality_index'])['items']}
    profiles={p['id']:p for p in read(brief_file.parent/'style-profiles.json')['profiles']}
    profile=profiles[spec['profile']]; references=[]
    for item in spec['references']:
        match=quality[item['key']]
        allowed=('primary_training_candidate','psd_technique_reference') if item['role']=='总平' else ('detail_reference_only','psd_technique_reference')
        if match['visual_review']!='reviewed' or match['disposition'] not in allowed:
            raise ValueError('Reference is in the wrong reviewed cohort: '+item['key'])
        if file_hash(match['image_path'])!=match['image_sha256_actual']:
            raise ValueError('Reference image identity changed: '+item['key'])
        folder=Path(match['image_path']).parent
        inv_path=folder/'inventory.json'
        if item['key'].startswith('psd:') and inv_path.is_file():
            inv=read(inv_path); detail=folder/'detail-review.jpg'
            if file_hash(inv['source'])!=inv['source_sha256'] or inv['source_sha256']!=item['key'].split(':')[1]:
                raise ValueError('Reference identity changed: '+item['key'])
            layers=[{'index':i,'path':inv['layers'][i]['path'],'layer_id':inv['layers'][i]['layer_id']} for i in item.get('layers',[])]
            sample={}
            if item.get('sample_points'):
                if file_hash(detail)!=item['detail_sha256']:raise ValueError('Reference crop changed')
                with Image.open(detail) as im:
                    for key,(x,y) in item['sample_points'].items():
                        patch=im.convert('RGB').crop((x-7,y-7,x+8,y+8));rgb=np.median(np.asarray(patch),axis=(0,1)).astype(int)
                        sample[key]=dict(x=x,y=y,hex=''.join('%02X'%v for v in rgb))
            references.append(dict(role=item['role'],file=inv['source'],sha256=inv['source_sha256'],image=match['image_path'],cohort=match['cohort'],training_tier=match.get('training_tier'),disposition=match['disposition'],layers=layers,samples=sample))
        else:
            sample={}
            if item.get('sample_points'):
                with Image.open(match['image_path']) as im:
                    for key,(x,y) in item['sample_points'].items():
                        patch=im.convert('RGB').crop((x-7,y-7,x+8,y+8));rgb=np.median(np.asarray(patch),axis=(0,1)).astype(int)
                        sample[key]=dict(x=x,y=y,hex=''.join('%02X'%v for v in rgb))
            references.append(dict(role=item['role'],file=match['image_path'],sha256=match['image_sha256_actual'],image=match['image_path'],source_url=match.get('source_url'),cohort=match['cohort'],training_tier=match.get('training_tier'),disposition=match['disposition'],layers=[],samples=sample))
    user_reference = spec.get('reference_image')
    if user_reference:
        image_path = root / user_reference['file']
        if file_hash(image_path) != user_reference['sha256']:
            raise ValueError('Project visual reference changed: '+str(image_path))
        references.append(dict(role='用户指定风格', file=str(image_path), sha256=user_reference['sha256'],
                               samples=user_reference['samples']))
    tree_dir=root/'分析成果/植物素材'; trees={r['id']:r for r in read(tree_dir/'assets.json')['assets']}
    bundle = read(PLAN_LIBRARY / 'catalog.json')
    for record in bundle['trees']:
        trees[record['id']] = dict(record, file=str(PLAN_LIBRARY / record['file']), source=str(root / record['source']))
    focal_ids=set(spec.get('focal_crowns') or [])
    tree_ids=set(spec['small_crowns']+spec['large_crowns']) | focal_ids | set(style_ids)
    materials={m['id']:m for m in read(root/'分析成果/材质库/materials.json')['materials']}
    for record in bundle['textures']:
        materials[record['id']] = dict(record, path=str(PLAN_LIBRARY / record['file']))
    for key,record in read(INDEX)['tiles'].items():
        materials[key]=dict(record,path=str(PLAN_LIBRARY/record['file']))
    family=spec.get('asset_selection') or {}
    understory={}
    branch_art={}
    if family.get('format')=='reference_psd':
        catalog=(brief_file.parent/family['catalog']).resolve()
        manifest=read(catalog)
        source=(root/manifest['source']).resolve()
        if (file_hash(catalog)!=family['catalog_sha256'] or file_hash(source)!=manifest['source_sha256']
                or manifest['source_sha256']!=family['source_sha256']):
            raise ValueError('Reference PSD or original crop catalog changed')
        directory=root/manifest['directory']
        family['catalog_file']=str(catalog)
        for key,record in manifest['plants'].items():
            original=dict(record,file=str(directory/record['file']),source=str(source),source_sha256=family['source_sha256'],
                          single_tree_usable=record['role']=='crown',visual_style='original_layer')
            if record['role']=='branch':
                if file_hash(original['file'])!=original['png_sha256']:
                    raise ValueError('Changed branch texture '+key)
                branch_art[key]=original
            else:
                trees[key]=original
        for key,record in manifest['materials'].items():
            materials[key]=dict(record,id=key,path=str(directory/record['file']))
        read_source_layers(branch_art.values(),check_pixels=True)
    if family.get('format')=='plant_pack':
        catalog=(brief_file.parent/family['source']).resolve()
        if file_hash(catalog)!=family['source_sha256']:
            raise ValueError('The reviewed plant-pack catalog changed: '+str(catalog))
        manifest=read(catalog)
        pack=root/manifest['directory']
        family['catalog_file']=str(catalog)
        for key,record in manifest['plants'].items():
            path=str(pack/record['file'])
            if record['role'] not in ('crown','understory'):
                raise ValueError('Unrecognized plant role: '+key)
            is_tree=record['role']=='crown'
            pool=trees if is_tree else understory
            pool[key]=dict(id=key,file=path,source=path,source_kind='transparent_png',png_sha256=record['sha256'],
                           source_sha256=record['sha256'],pack_sha256=family['source_sha256'],size_px=record['size_px'],
                           single_tree_usable=is_tree,visual_style='watercolor_crown' if is_tree else 'herbaceous_or_aquatic_non_tree')
        for key,record in manifest['materials'].items():
            materials[key]=dict(id=key,path=str(pack/record['file']),sha256=record['sha256'])
    if family.get('format')=='style_specimen':
        cand=(brief_file.parent/family['catalog']).resolve()
        catalog=cand if cand.is_file() else (brief_file.parents[1]/family['catalog']).resolve()
        if file_hash(catalog)!=family['catalog_sha256']:
            raise ValueError('The style-taxonomy specimen catalog changed: '+str(catalog))
        manifest=read(catalog)
        family['catalog_file']=str(catalog)
        tree_ids |= set(family.get('accent_crowns') or [])
        for key,record in (manifest.get('crown_assets') or {}).items():
            path=str((root/record['file']).resolve())
            trees[key]=dict(
                id=key,file=path,source=path,source_kind='transparent_png',
                png_sha256=record['sha256'],source_sha256=record['sha256'],
                pack_sha256=family['catalog_sha256'],size_px=record['size_px'],
                single_tree_usable=True,visual_style=record.get('visual_style','style_specimen_crown'),
            )
    source_boards={}
    for identifier in tree_ids:
        r=trees[identifier];r['file']=str(tree_dir/r['file'])
        selected_family=spec.get('asset_selection') or {}
        if selected_family.get('case')=='reference' and r.get('pack_sha256',r['source_sha256'])!=selected_family['source_sha256']:
            raise ValueError('Tree cutout is from a different reference board: '+identifier)
        if file_hash(r['file'])!=r['png_sha256']:raise ValueError('Plant PNG differs from the source inventory: '+identifier)
        if r.get('single_tree_usable') is False or (identifier in style_ids and r.get('single_tree_usable') is not True):
            raise ValueError('Plant motif is not single-tree usable (multi-plant cluster or non-tree): '+identifier)
        is_focal_only=identifier in focal_ids and identifier not in set(spec['small_crowns']+spec['large_crowns'])
        if r.get('is_stylized_line_overlay') is True:
            if is_focal_only:
                if not (spec.get('allow_focal_stylized_crowns', False) or spec.get('allow_stylized_crowns', False)):
                    raise ValueError('Stylized focal white-line crown disallowed unless allow_focal_stylized_crowns=true: '+identifier)
            elif not spec.get('allow_stylized_crowns', False):
                raise ValueError('Stylized white-line overlay crown disallowed unless allow_stylized_crowns=true: '+identifier)
        source_boards[r['source']]=r['source_sha256']
    for path,digest in source_boards.items():
        if file_hash(path)!=digest:raise ValueError('Source plant PSD changed: '+path)
    for key, value in read_source_layers([trees[key] for key in tree_ids], case=family.get('id')).items():
        trees[key]['source_layer_opacity']=value
    surfaces=[r for r in spec['surfaces'] if not r.get('case_flat_fill')]
    selected = verified_materials(materials, surfaces, extra=manifest["materials"] if family.get("format") == "reference_psd" else ())
    guardrail_checks=dict(
        single_tree_crowns_verified=True,
        allow_stylized_crowns=bool(spec.get('allow_stylized_crowns', False)),
        allow_focal_stylized_crowns=bool(spec.get('allow_focal_stylized_crowns', False)),
        defringe_crowns=bool(spec.get('defringe_crowns', True)),
        checked_crown_count=len(tree_ids),
        large_fill_seam_guard_verified=True,
        checked_material_count=len(selected),
    )
    return dict(profile=profile['id'],profile_name=profile['name'],references=references,crowns={k:trees[k] for k in sorted(tree_ids)},materials=selected,understory=understory,branch_art=branch_art,
                asset_selection=spec.get('asset_selection'),
                guardrail_checks=guardrail_checks,
                rights='User-supplied asset library. Distribution rights are governed by the original project/asset licences; no separate licence certificates were supplied.',
                render_recipe=spec['surfaces'])


@lru_cache(maxsize=16)
def source_tree(file):
    with Image.open(file) as image:return image.convert('RGBA')


def measure_white_fringe(image):
    """Measure bright low-saturation white-matte contamination along semi-transparent and rim pixels."""
    rgba=np.asarray(image.convert('RGBA'),dtype=np.float32)
    rgb=rgba[:,:,:3]; alpha=rgba[:,:,3]
    lum=0.299*rgb[:,:,0]+0.587*rgb[:,:,1]+0.114*rgb[:,:,2]
    max_c=rgb.max(axis=2); min_c=rgb.min(axis=2)
    sat=(max_c-min_c)/np.maximum(max_c,1.0)
    core_mask=(alpha>=235)
    core_img=Image.fromarray((core_mask.astype(np.uint8)*255),'L')
    eroded=np.asarray(core_img.filter(ImageFilter.MinFilter(5)),dtype=np.uint8)>128
    donor=eroded & ~((lum>195) & (sat<0.22))
    if not np.any(donor):
        donor=core_mask
    interior_lum=float(np.median(lum[donor])) if np.any(donor) else 120.0
    semi=(alpha>=16) & (alpha<=242)
    semi_count=int(np.count_nonzero(semi))
    if semi_count==0:
        return dict(interior_luma=round(interior_lum,1),edge_luma=round(interior_lum,1),edge_delta_luma=0.0,white_edge_ratio=0.0,semi_pixels=0)
    edge_lum=float(np.mean(lum[semi]))
    white_edge=semi & (lum>max(168.0,interior_lum+32.0)) & (sat<0.30)
    return dict(
        interior_luma=round(interior_lum,1),
        edge_luma=round(edge_lum,1),
        edge_delta_luma=round(edge_lum-interior_lum,1),
        white_edge_ratio=round(float(np.count_nonzero(white_edge))/semi_count,4),
        semi_pixels=semi_count,
    )


def defringe_rgba(image, mode='white_matte'):
    """Remove white-matte halos from cutout foliage via white un-blending and local interior color decontamination."""
    if not mode or mode=='none':
        return image.convert('RGBA')
    rgba=np.asarray(image.convert('RGBA'),dtype=np.float32).copy()
    rgb=rgba[:,:,:3]; a_u8=rgba[:,:,3]; alpha=a_u8/255.0
    if not np.any(a_u8>0):
        return image.convert('RGBA')
    lum=0.299*rgb[:,:,0]+0.587*rgb[:,:,1]+0.114*rgb[:,:,2]
    max_c=rgb.max(axis=2); min_c=rgb.min(axis=2)
    sat=(max_c-min_c)/np.maximum(max_c,1.0)

    core=(a_u8>=230)
    eroded=np.asarray(Image.fromarray((core.astype(np.uint8)*255),'L').filter(ImageFilter.MinFilter(5)),dtype=np.uint8)>128
    non_white=~((lum>185.0) & (sat<0.24))
    donor=eroded & non_white
    if np.count_nonzero(donor)<20:
        donor=core & non_white
    if np.count_nonzero(donor)<10:
        donor=(a_u8>=128)
    if not np.any(donor):
        return image.convert('RGBA')

    global_rgb=np.median(rgb[donor],axis=0)
    donor_f=donor.astype(np.float32)
    radius=max(3.0,min(10.0,min(rgba.shape[0],rgba.shape[1])/48.0))
    blur=ImageFilter.GaussianBlur(radius=radius)
    w_blur=np.asarray(Image.fromarray(np.clip(donor_f*255.0,0,255).astype(np.uint8),'L').filter(blur),dtype=np.float32)/255.0
    local_rgb=np.empty_like(rgb)
    for ch in range(3):
        ch_img=Image.fromarray(np.clip(rgb[:,:,ch]*donor_f,0,255).astype(np.uint8),'L').filter(blur)
        num=np.asarray(ch_img,dtype=np.float32)
        local_rgb[:,:,ch]=np.where(w_blur>0.015,num/np.maximum(w_blur,0.015),global_rgb[ch])
    local_lum=0.299*local_rgb[:,:,0]+0.587*local_rgb[:,:,1]+0.114*local_rgb[:,:,2]

    trans_near=np.asarray(Image.fromarray(((a_u8<245).astype(np.uint8)*255),'L').filter(ImageFilter.MaxFilter(7)),dtype=np.uint8)>128
    edge_band=trans_near & (a_u8>0)

    if mode=='edge_only':
        semi=(a_u8>0) & (a_u8<195)
        whiteness=np.clip((lum-local_lum-24.0)/75.0,0.0,1.0)*np.clip((0.26-sat)/0.22,0.0,1.0)
        w=np.where(semi,np.clip(whiteness*0.85,0.0,0.9),0.0)
        rgb=rgb*(1.0-w[:,:,None])+local_rgb*w[:,:,None]
        alpha=np.where(semi & (whiteness>0.45) & (alpha<0.45),alpha*(1.0-0.7*whiteness),alpha)
        out=np.dstack([np.clip(np.round(rgb),0,255),np.clip(np.round(alpha*255.0),0,255)]).astype(np.uint8)
        return Image.fromarray(out,'RGBA')

    semi=(a_u8>0) & (a_u8<250)
    a_eff=np.maximum(alpha,0.28)
    unmatted=np.clip((rgb-(1.0-a_eff[:,:,None])*255.0)/a_eff[:,:,None],0.0,255.0)
    bright_excess=np.clip((lum-local_lum-6.0)/52.0,0.0,1.0)
    unmatte_mix=np.where(semi,bright_excess*np.clip((1.0-alpha)*1.8+0.25,0.0,1.0),0.0)
    rgb=rgb*(1.0-unmatte_mix[:,:,None])+unmatted*unmatte_mix[:,:,None]

    lum2=0.299*rgb[:,:,0]+0.587*rgb[:,:,1]+0.114*rgb[:,:,2]
    max2=rgb.max(axis=2); min2=rgb.min(axis=2)
    sat2=(max2-min2)/np.maximum(max2,1.0)
    whiteness=np.clip((lum2-local_lum-12.0)/62.0,0.0,1.0)*np.clip((0.36-sat2)/0.28,0.0,1.0)

    semi_decon=np.where(semi,np.clip(whiteness*0.95+(1.0-alpha)*0.45*np.clip((lum2-local_lum)/55.0,0.0,1.0),0.0,0.96),0.0)
    rim_decon=np.where(edge_band & (~semi) & (lum2>145.0),np.clip(whiteness*0.90,0.0,0.92),0.0)
    decon=np.maximum(semi_decon,rim_decon)
    rgb=rgb*(1.0-decon[:,:,None])+local_rgb*decon[:,:,None]

    dust=edge_band & (lum>218.0) & (sat<0.15) & (alpha<0.85)
    alpha=np.where(dust,alpha*0.20,alpha)
    alpha=np.where(semi & (whiteness>0.55) & (alpha<0.55),alpha*(1.0-0.55*whiteness),alpha)

    out=np.dstack([np.clip(np.round(rgb),0,255),np.clip(np.round(alpha*255.0),0,255)]).astype(np.uint8)
    return Image.fromarray(out,'RGBA')


@lru_cache(maxsize=32)
def source_tree_processed(file, defringe=False, defringe_mode='white_matte'):
    art=source_tree(file)
    if defringe and defringe_mode and defringe_mode!='none':
        return defringe_rgba(art,mode=defringe_mode)
    return art


@lru_cache(maxsize=180)
def crown_image(file, diameter, turn, desaturate=0.0, opacity=1.0, defringe=False, defringe_mode='white_matte',
                tint_hex=None, tint_strength=0.0, saturation=1.0, brightness=1.0,
                night_darken=0.0, rim_glow_hex=None):
    """Use full alpha, optional white-fringe removal, keep artwork aspect and its registered box-center anchor."""
    art=source_tree_processed(file,bool(defringe),defringe_mode or 'white_matte')
    scale=diameter/max(art.size); wh=tuple(max(1,round(v*scale)) for v in art.size)
    scaled=art.resize(wh,Image.Resampling.LANCZOS); im=Image.new('RGBA',(diameter,diameter))
    im.alpha_composite(scaled,((diameter-wh[0])//2,(diameter-wh[1])//2))
    if turn!=0:
        im=im.transpose((Image.Transpose.ROTATE_90,Image.Transpose.ROTATE_180,Image.Transpose.ROTATE_270)[turn-1])
    desat=max(0.0,min(1.0,float(desaturate or 0.0)))
    sat_scale=max(0.0,min(2.0,float(saturation if saturation is not None else 1.0)))*(1.0-desat)
    bri_scale=max(0.3,min(1.8,float(brightness if brightness is not None else 1.0)))
    nd=max(0.0,min(0.85,float(night_darken or 0.0)))
    if nd>0.0:
        bri_scale=max(0.18,bri_scale*(1.0-nd))
    op=max(0.05,min(1.0,float(opacity if opacity is not None else 1.0)))
    t_str=max(0.0,min(0.85,float(tint_strength or 0.0))) if tint_hex else 0.0
    if abs(sat_scale-1.0)>1e-4 or abs(bri_scale-1.0)>1e-4 or t_str>0.0 or (nd>0.0 and rim_glow_hex):
        alpha=im.getchannel('A')
        rgb_img=im.convert('RGB')
        if abs(sat_scale-1.0)>1e-4:
            rgb_img=ImageEnhance.Color(rgb_img).enhance(sat_scale)
        if abs(bri_scale-1.0)>1e-4:
            rgb_img=ImageEnhance.Brightness(rgb_img).enhance(bri_scale)
        if t_str>0.0:
            cleaned=str(tint_hex).strip().lstrip('#')
            if len(cleaned)==6:
                arr=np.asarray(rgb_img,dtype=np.float32)
                tgt=np.asarray(list(bytes.fromhex(cleaned)),dtype=np.float32)
                a_mask=np.asarray(alpha,dtype=np.uint8)>=40
                if np.any(a_mask):
                    src_mean=arr[a_mask].mean(axis=0)
                    shifted=arr+(tgt-src_mean)*t_str
                    arr=np.clip(shifted,0,255)
                    rgb_img=Image.fromarray(arr.astype(np.uint8),'RGB')
        if nd>0.0 and rim_glow_hex:
            cleaned=str(rim_glow_hex).strip().lstrip('#')
            if len(cleaned)==6:
                arr=np.asarray(rgb_img,dtype=np.float32)
                glow=np.asarray(list(bytes.fromhex(cleaned)),dtype=np.float32)
                a_f=np.asarray(alpha,dtype=np.float32)/255.0
                inner=np.asarray(alpha.filter(ImageFilter.MinFilter(5)),dtype=np.float32)/255.0
                rim=np.clip((a_f-inner)*1.6,0.0,1.0)
                arr=np.clip(arr*(1.0-0.42*rim[:,:,None])+glow[None,None,:]*(0.52*rim[:,:,None]),0,255)
                rgb_img=Image.fromarray(arr.astype(np.uint8),'RGB')
        im=rgb_img.convert('RGBA'); im.putalpha(alpha)
    if op<1.0:
        arr=np.asarray(im,dtype=np.uint8).copy()
        arr[:,:,3]=np.clip(np.round(arr[:,:,3].astype(np.float32)*op),0,255).astype(np.uint8)
        im=Image.fromarray(arr,'RGBA')
    return im


CROWN_OPTIONS = ('desaturate', 'opacity', 'defringe', 'defringe_mode',
                 'tint_hex', 'tint_strength', 'saturation', 'brightness',
                 'night_darken', 'rim_glow_hex')


def rendered_crown(record, diameter=None):
    return crown_image(record['master'], diameter if diameter is not None else record['diameter'], record['turn'],
                       **{k: record[k] for k in CROWN_OPTIONS if k in record})


def displayed_crown(image, opacity):
    if opacity==255:
        return image
    output=image.copy()
    output.putalpha(image.getchannel('A').point(lambda a: (a*opacity+127)//255))
    return output


def crown_worker(task):
    if isinstance(task,dict):
        file=task['file']
        image=rendered_crown(task)
    elif len(task)==4:
        source,diameter,turn,file=task
        image=crown_image(source,diameter,turn)
    else:
        source,diameter,turn,file,desaturate,opacity=task
        image=crown_image(source,diameter,turn,desaturate=desaturate,opacity=opacity)
    image.save(file,compress_level=2)
    return Path(file).name,hashlib.sha256(image.tobytes()).hexdigest(),os.getpid()


def bind_crowns(trees, cfg, library, out):
    tasks={}; spec=cfg['training']
    treatment=spec.get('crown_treatment') or {}
    desaturate=float(treatment.get('desaturate',0.0) or 0.0)
    opacity=float(treatment.get('opacity',1.0) if treatment.get('opacity') is not None else 1.0)
    tint_hex=treatment.get('tint_hex')
    tint_strength=float(treatment.get('tint_strength',0.0) or 0.0)
    saturation=float(treatment.get('saturation',1.0) if treatment.get('saturation') is not None else 1.0)
    brightness=float(treatment.get('brightness',1.0) if treatment.get('brightness') is not None else 1.0)
    night_darken=float(treatment.get('night_darken',0.0) or 0.0)
    rim_glow_hex=treatment.get('rim_glow_hex')
    defringe_enabled=bool(spec.get('defringe_crowns', True))
    focal_handles=set(spec.get('focal_tree_handles') or [])
    focal_crowns=list(spec.get('focal_crowns') or [])
    sel_meta=spec.get('asset_selection') or {}
    is_specimen=sel_meta.get('format')=='style_specimen'
    accent_crowns=list(sel_meta.get('accent_crowns') or []) if is_specimen else []
    accent_ratio=float(sel_meta.get('accent_ratio',0.0) or 0.0) if is_specimen else 0.0
    focal_opacity=float(treatment.get('focal_opacity',0.82) if treatment.get('focal_opacity') is not None else 0.82)
    focal_desat=float(treatment.get('focal_desaturate',0.0) or 0.0)
    focal_tint_hex=treatment.get('focal_tint_hex')
    focal_tint_strength=float(treatment.get('focal_tint_strength',0.0) or 0.0)
    allowed=set(spec['asset_selection']['allowed']) if spec.get('asset_selection') else None
    for tree in trees:
        h=tree['motif_index'] if 'motif_index' in tree else int(tree['handle'],16)
        diameter=max(1,round(2*tree['r']*tree.get('symbol_scale',1.0)))
        is_specimen_accent=bool(is_specimen and accent_crowns and accent_ratio>0.0 and ((h*2654435761)%1000)/1000.0<accent_ratio)
        is_focal=bool((focal_crowns and tree['handle'] in focal_handles) or is_specimen_accent)
        t_nd=night_darken; t_rim=None
        if is_specimen_accent:
            choices=accent_crowns
            t_op=opacity; t_desat=desaturate*0.5; t_tint=tint_hex; t_tstr=tint_strength*0.5; t_sat=saturation; t_bri=brightness
            t_nd=night_darken*0.55 if night_darken>0 else 0.0
            t_rim=rim_glow_hex
        elif focal_crowns and tree['handle'] in focal_handles:
            choices=focal_crowns
            t_op=focal_opacity; t_desat=focal_desat; t_tint=focal_tint_hex; t_tstr=focal_tint_strength; t_sat=1.0; t_bri=1.0
        else:
            choices=spec['large_crowns'] if diameter>=spec['large_at_px'] else spec['small_crowns']
            t_op=opacity; t_desat=desaturate; t_tint=tint_hex; t_tstr=tint_strength; t_sat=saturation; t_bri=brightness
        key=choices[h%len(choices)];turn=(h//len(choices))%4
        if (spec.get('asset_selection') or {}).get('preserve_orientation'):
            turn=0
        defringe=defringe_enabled
        if 'style_asset_id' in tree:
            key=tree['style_asset_id']
            t_op,t_desat,t_tint,t_tstr,t_sat,t_bri=1.0,0.0,None,0.0,1.0,1.0
            if night_darken>0.0 and tree.get('presentation_accent'):
                t_nd=night_darken*0.28
                t_rim=rim_glow_hex
                defringe=defringe_enabled
            else:
                t_nd,t_rim=0.0,None
                defringe=False
        if allowed is not None and key not in allowed:
            raise ValueError(f"Crown {key} is outside the selected CASE {spec['asset_selection']['id']}")
        meta=library['crowns'][key]; master=meta['file']
        tree.pop('native_shadow', None)
        tree['source_layer_id'] = meta.get('layer_id')
        override = spec.get('custom_shadow') or {}
        tree['shadow_mode'] = 'source_pixels' if meta.get('source_case_id') and not override else 'generic'
        if meta.get('source_shadow'):
            shadow=meta['source_shadow']
            tree['shadow_mode'] = 'custom_fx' if override else 'native_fx'
            rgba=shadow['color']
            scale=diameter/max(meta['size_px'])
            tree['native_shadow']=dict(enabled=True,present=True,showInDialog=True,antialiased=False,
                contour=dict(name='线性',curve=[dict(x=0,y=0),dict(x=255,y=255)]),
                blendMode='multiply',color=dict(zip(('r','g','b'),rgba)),
                opacity=override.get('opacity', shadow['opacity']/100),angle=shadow['angle'],
                useGlobalLight=bool(meta.get('source_case_id')),
                distance=dict(value=round(shadow['distance']*scale,3),units='Pixels'),
                # Photoshop caps Drop Shadow Size at 250 px on native save.
                size=dict(value=min(250,round(override.get('blur_px',shadow['size']*scale),3)),units='Pixels'),
                choke=dict(value=shadow['choke'],units='Pixels'),
                noise=shadow['noise']/100,layerConceals=True)
        if spec.get('source_crown_appearance'):
            t_op,t_desat,t_tint,t_tstr,t_sat,t_bri=1.,0.,None,0.,1.,1.
            t_nd,t_rim=0.0,None
            # Only reviewed edge corrections may change a source-faithful motif.
            defringe=defringe_enabled and key in spec.get('correct_halo_ids',[])
        if (spec.get('asset_selection') and spec['asset_selection'].get('case') not in ('reference','specimen')) or 'style_asset_id' in tree:
            t_op,t_desat,t_tint,t_tstr,t_sat,t_bri=1.,0.,None,0.,1.,1.
            t_nd,t_rim=0.0,None
            defringe=False
        if is_specimen:
            defringe=False
        tree['layer_opacity']=meta.get('source_layer_opacity',255)
        d_mode=meta.get('defringe_mode')
        if not d_mode:
            vs=meta.get('visual_style','')
            if vs=='translucent_ghost_crown': d_mode='none'
            elif vs=='stylized_white_line_crown' or meta.get('is_stylized_line_overlay'): d_mode='edge_only'
            else: d_mode='white_matte'
        tag_parts=[f'{key}-{diameter}-R{turn*90}']
        if defringe and d_mode!='none': tag_parts.append(f'DF{d_mode[:2]}')
        if t_desat>0.0: tag_parts.append(f'D{round(t_desat*100)}')
        if t_op<1.0: tag_parts.append(f'O{round(t_op*100)}')
        if t_tint and t_tstr>0.0: tag_parts.append(f'T{str(t_tint).lstrip("#")[:6]}-{round(t_tstr*100)}')
        if abs(t_sat-1.0)>1e-3: tag_parts.append(f'S{round(t_sat*100)}')
        if abs(t_bri-1.0)>1e-3: tag_parts.append(f'B{round(t_bri*100)}')
        if t_nd>0.0: tag_parts.append(f'ND{round(t_nd*100)}')
        if t_rim: tag_parts.append(f'RM{str(t_rim).lstrip("#")[:6]}')
        file=str(out/('-'.join(tag_parts)+'.png'))
        tasks[file]=dict(
            master=master,diameter=diameter,turn=turn,file=file,
            desaturate=t_desat,opacity=t_op,defringe=defringe,defringe_mode=d_mode,
            tint_hex=t_tint,tint_strength=t_tstr,saturation=t_sat,brightness=t_bri,
            night_darken=t_nd,rim_glow_hex=t_rim,
        )
        cx,cy=tree['center']
        tree.update(
            asset_id=key,turn=turn,master=master,stamp=file,
            left=round(cx-diameter/2),top=round(cy-diameter/2),diameter=diameter,
            desaturate=t_desat,opacity=t_op,defringe=defringe,defringe_mode=d_mode,
            tint_hex=t_tint,tint_strength=t_tstr,saturation=t_sat,brightness=t_bri,
            night_darken=t_nd,rim_glow_hex=t_rim,
            is_focal_tree=is_focal,
        )
    return list(tasks.values())


def bbox(loops):
    arr=np.concatenate([np.asarray(r) for r in loops]);return (math.floor(arr[:,0].min())-1,math.floor(arr[:,1].min())-1,math.ceil(arr[:,0].max())+2,math.ceil(arr[:,1].max())+2)


def local_mask(loops,box):
    x,y,r,b=box; mask=Image.new('1',(r-x,b-y))
    for ring in loops:
        part=Image.new('1',mask.size);ImageDraw.Draw(part).polygon([(xx-x,yy-y) for xx,yy in ring],fill=1);mask=ImageChops.logical_xor(mask,part)
    return mask.convert('L')


def layer_record(image,box,path,name):
    trimmed=image.getbbox()
    if trimmed is None:raise ValueError('Empty material layer: '+name)
    image.crop(trimmed).save(path,compress_level=2)
    return dict(name=name,file=str(path),left=box[0]+trimmed[0],top=box[1]+trimmed[1])


def texture_window(tile, box, origin):
    """Mirror the tile in registered sheet coordinates, including negative offsets."""
    def indices(start, end, anchor, span):
        pos = (np.arange(start, end) - anchor) % (2*span)
        return np.minimum(pos, 2*span-1-pos)
    x, y, r, b = box
    xs = indices(x, r, origin[0], tile.width)
    ys = indices(y, b, origin[1], tile.height)
    return Image.fromarray(np.asarray(tile)[ys[:, None], xs])


def seamless_swatch_pixels(tile, box, target_size, seed):
    """Synthesize reflection-free seamless turf while keeping 100% original swatch RGB pixels."""
    x, y, r, b = box
    w, h = r - x, b - y
    source = np.asarray(tile.convert('RGB'))
    sh, sw = source.shape[:2]
    tw = max(8, int(round(target_size[0])))
    th = max(8, int(round(target_size[1])))
    scale_x = sw / tw
    scale_y = sh / th
    # Keep every patch strictly smaller than the source swatch so coordinates never reflect or wrap.
    step_x = max(12, min(round(tw * 0.41), max(12, int((sw - 2) / (2.0 * scale_x * 1.07)))))
    step_y = max(12, min(round(th * 0.41), max(12, int((sh - 2) / (2.0 * scale_y * 1.07)))))
    side_x = 2 * step_x
    side_y = 2 * step_y
    bx = np.sin(math.pi * (np.arange(side_x, dtype=np.float32) + 0.5) / side_x) ** 2
    by = np.sin(math.pi * (np.arange(side_y, dtype=np.float32) + 0.5) / side_y) ** 2
    weights = np.outer(by, bx).astype(np.float32)
    surface = np.zeros((h, w, 3), dtype=np.uint8)
    normal = np.zeros((h, w), dtype=np.float32)

    row_start = y // step_y - 2
    row_end = (b - 1) // step_y + 2
    for row in range(row_start, row_end):
        row_shift = (step_x // 2) if (row & 1) else 0
        col_start = (x - row_shift) // step_x - 2
        col_end = (r - 1 - row_shift) // step_x + 2
        for col in range(col_start, col_end):
            rng = np.random.default_rng((col * 73856093 ^ row * 19349663 ^ seed) & 0xffffffff)
            jx = int(rng.integers(-max(1, step_x // 6), max(2, step_x // 6 + 1)))
            jy = int(rng.integers(-max(1, step_y // 6), max(2, step_y // 6 + 1)))
            ox = col * step_x + row_shift + jx
            oy = row * step_y + jy
            left, top = max(x, ox), max(y, oy)
            right, bottom = min(r, ox + side_x), min(b, oy + side_y)
            if left >= right or top >= bottom:
                continue
            oriented = source
            if rng.integers(0, 2):
                oriented = oriented[:, ::-1]
            if rng.integers(0, 2):
                oriented = oriented[::-1, :]
            freq = float(rng.uniform(0.93, 1.06))
            max_u = int(math.floor((side_x - 1) * freq * scale_x))
            max_v = int(math.floor((side_y - 1) * freq * scale_y))
            if max_u >= sw:
                freq = min(freq, (sw - 1.001) / max(1.0, (side_x - 1) * scale_x))
                max_u = int(math.floor((side_x - 1) * freq * scale_x))
            if max_v >= sh:
                freq = min(freq, (sh - 1.001) / max(1.0, (side_y - 1) * scale_y))
                max_v = int(math.floor((side_y - 1) * freq * scale_y))
            dx = int(rng.integers(0, max(1, sw - max_u)))
            dy = int(rng.integers(0, max(1, sh - max_v)))
            px = np.arange(left - ox, right - ox, dtype=np.float32)
            py = np.arange(top - oy, bottom - oy, dtype=np.float32)
            u = np.clip(dx + np.floor(px * freq * scale_x).astype(np.int32), 0, sw - 1)
            v = np.clip(dy + np.floor(py * freq * scale_y).astype(np.int32), 0, sh - 1)
            crop = oriented[v[:, None], u[None, :]]
            kernel = weights[top - oy:bottom - oy, left - ox:right - ox]
            dest = (slice(top - y, bottom - y), slice(left - x, right - x))
            rand_tile = rng.random((side_y, side_x), dtype=np.float32)[top - oy:bottom - oy, left - ox:right - ox]
            use_patch = rand_tile * (normal[dest] + kernel) < kernel
            surface[dest][use_patch] = crop[use_patch]
            normal[dest] += kernel
    if np.any(normal <= 0):
        xs = np.arange(x, r) % sw
        ys = np.arange(y, b) % sh
        fallback = source[ys[:, None], xs[None, :]]
        surface[normal <= 0] = fallback[normal <= 0]
    return surface


def vegetation_pixels(tile, box, seed, reflect_edges=False, source_size=None):
    """Overlap sampled grass patches in global sheet coordinates, breaking mirrored repeats."""
    x,y,r,b=box; source=np.asarray(tile); th,tw=source.shape[:2]
    step=max(20,round(max(source_size or (tw,th))*.79));side=2*step
    band=np.sin(math.pi*(np.arange(side)+.5)/side)**2;weights=np.outer(band,band).astype(np.float32)
    surface=np.zeros((b-y,r-x,3),np.uint8 if source_size else np.float32)
    normal=np.zeros(surface.shape[:2],np.float32)
    for row in range(y//step-1,(b-1)//step+1):
        for col in range(x//step-1,(r-1)//step+1):
            ox,oy=col*step,row*step;left,top=max(x,ox),max(y,oy);right,bottom=min(r,ox+side),min(b,oy+side)
            if left>=right or top>=bottom:continue
            random=np.random.default_rng((col*73856093 ^ row*19349663 ^ seed) & 0xffffffff)
            turn=int(random.integers(0,4));oriented=np.rot90(source,turn);hh,ww=oriented.shape[:2]
            dx,dy=random.integers(0,[ww,hh]);frequency=random.uniform(.76,1.42)
            px=np.arange(left-ox,right-ox);py=np.arange(top-oy,bottom-oy)
            scale_x, scale_y = (ww / source_size[0], hh / source_size[1]) if source_size else (1., 1.)
            u=(px*frequency*scale_x).astype(int)+dx
            v=(py*frequency*scale_y).astype(int)+dy
            if reflect_edges:
                u=u%(2*ww);v=v%(2*hh)
                u=np.minimum(u,2*ww-1-u);v=np.minimum(v,2*hh-1-v)
            crop=oriented[(v%hh)[:,None],(u%ww)[None,:]]
            kernel=weights[top-oy:bottom-oy,left-ox:right-ox];dest=(slice(top-y,bottom-y),slice(left-x,right-x))
            if source_size:
                # Weighted selection blends patch boundaries while keeping every output RGB in the original swatch.
                random_samples = random.random((side,side), dtype=np.float32)[top-oy:bottom-oy,left-ox:right-ox]
                use_patch = random_samples * (normal[dest] + kernel) < kernel
                surface[dest][use_patch] = crop[use_patch]
            else:
                surface[dest]+=(crop.astype(np.float32)*random.uniform(.965,1.035))*kernel[:,:,None]
            normal[dest]+=kernel
    if source_size:
        return surface
    return np.clip(surface/normal[:,:,None],0,255).astype(np.uint8)


def material_pixels(source,rule,objects,cutouts,px_per_m):
    boxes=[bbox(o['loops']) for o in objects];box=(min(b[0] for b in boxes),min(b[1] for b in boxes),max(b[2] for b in boxes),max(b[3] for b in boxes))
    x,y,r,b=box;w,h=r-x,b-y; mask=Image.new('L',(w,h));alpha=round(rule['opacity']*255)
    for region,area in zip(objects,boxes):
        shape=local_mask(region['loops'],area);mask.paste(alpha,(area[0]-x,area[1]-y),shape)
    for obj in cutouts:
        area=bbox(obj['loops'])
        if area[2]<=x or area[0]>=r or area[3]<=y or area[1]>=b:continue
        shape=local_mask(obj['loops'],area);mask.paste(0,(area[0]-x,area[1]-y),shape)
    original_case = rule.get('case_role') and not rule.get('native_material_role')
    with Image.open(source) as raw:
        tile=raw.convert('RGB')
        uniform=original_case and all(low==high for low,high in tile.getextrema())
        width=max(4,round(px_per_m*rule['display_repeat_m']))
        tile=tile.resize((width,max(4,round(width*tile.height/tile.width))),Image.Resampling.LANCZOS)
    tone = rule.get("custom_tone") or (rule.get("tone") if not original_case else None)
    if tone:
        rgb = np.asarray(tile, dtype=np.float32)
        target = np.asarray(list(bytes.fromhex(tone)))
        rgb = (rgb - rgb.mean(axis=(0, 1))) * rule.get("contrast", 1) + target
        tile = Image.fromarray(np.clip(rgb, 0, 255).astype("uint8"))
    tw,th=tile.size
    anchor_x,anchor_y=rule.get('texture_anchor_px',(0,0))
    registered=(x-anchor_x,y-anchor_y,r-anchor_x,b-anchor_y)
    if rule.get('original_turf_tile'):
        seed = int.from_bytes(hashlib.sha256((rule['asset'] + ':' + str(rule['original_turf_tile'])).encode()).digest()[:4], 'big')
        with Image.open(source) as original:
            pixels = seamless_swatch_pixels(original.convert('RGB'), registered, (tw, th), seed)
    elif original_case and rule.get('layout')=='vegetation':
        seed = int.from_bytes(hashlib.sha256(rule['asset'].encode()).digest()[:4], 'big')
        with Image.open(source) as original:
            pixels=vegetation_pixels(original.convert('RGB'),registered,seed,True,(tw,th))
    elif uniform:
        pixels=np.broadcast_to(np.asarray(tile)[0,0],(h,w,3))
    elif original_case:
        # Mirror and displace sample coordinates rather than shifting, blending or inventing RGB values.
        with Image.open(source) as original:
            swatch=np.asarray(original.convert('RGB'))
        sh,sw=swatch.shape[:2]
        xx=np.arange(registered[0],registered[2])[None,:]; yy=np.arange(registered[1],registered[3])[:,None]
        if rule.get('straight_sample'):
            u=np.floor(xx*sw/tw).astype(int)%(2*sw)
            v=np.floor(yy*sh/th).astype(int)%(2*sh)
        else:
            u=np.floor((xx+.30*tw*np.sin(yy/(.9*th))+.22*tw*np.sin(xx/(1.7*tw)))*sw/tw).astype(int)%(2*sw)
            v=np.floor((yy+.28*th*np.cos(xx/(1.2*tw))+.23*th*np.sin(yy/(1.9*th)))*sh/th).astype(int)%(2*sh)
        pixels=swatch[np.minimum(v,2*sh-1-v),np.minimum(u,2*sw-1-u)]
    elif rule.get('layout')=='vegetation' or (rule.get('layout')=='water_reflective' and 'finish_opacity' in rule):
        seed = int.from_bytes(hashlib.sha256(rule['asset'].encode()).digest()[:4], 'big')
        pixels=vegetation_pixels(tile,registered,seed,rule.get('reflect_edges',False))
    elif rule.get('layout')=='water_reflective':
        seed = int.from_bytes(hashlib.sha256(rule['asset'].encode()).digest()[:4], 'big')
        pixels = vegetation_pixels(tile, box, seed).astype(np.float32)
        gx=np.linspace(0.0,1.0,w,dtype=np.float32)[None,:]; gy=np.linspace(0.0,1.0,h,dtype=np.float32)[:,None]
        wave=0.5+0.28*np.sin(gx*6.2+gy*2.8)+0.22*np.cos(gx*3.5-gy*5.1)
        pixels=pixels*(0.90+0.20*wave[:,:,None])+wave[:,:,None]*10.0
        inner_blur=np.asarray(mask.filter(ImageFilter.GaussianBlur(radius=14)),dtype=np.float32)/255.0
        shore_band=np.clip((alpha/255.0-inner_blur)*2.2,0.0,1.0)
        shore_tint=np.asarray([218.0,232.0,238.0],dtype=np.float32)
        pixels=pixels*(1.0-shore_band[:,:,None]*0.22)+shore_tint*(shore_band[:,:,None]*0.22)
        pixels=np.clip(pixels,0,255).astype(np.uint8)
    else:
        if rule.get('mirror',True):
            quad=Image.new('RGB',(tw*2,th*2));quad.paste(tile,(0,0));quad.paste(tile.transpose(Image.Transpose.FLIP_LEFT_RIGHT),(tw,0));quad.paste(tile.transpose(Image.Transpose.FLIP_TOP_BOTTOM),(0,th));quad.paste(tile.transpose(Image.Transpose.ROTATE_180),(tw,th));tile=quad;tw,th=tile.size
        if rule.get('asset_key') and rule.get('role') == 'stone_paving':
            xs = (np.arange(x,r)-anchor_x) % tw
            ys = (np.arange(y,b)-anchor_y) % th
        else:
            xs=(np.arange(x,r)+19)%tw;ys=(np.arange(y,b)+37)%th
        pixels=np.asarray(tile)[ys[:,None],xs[None,:]]
    image=Image.fromarray(pixels).convert('RGBA');image.putalpha(mask)
    return image,box


def material_worker(task):
    source,rule,objects,cutouts,px_per_m,file=task
    if rule.get('use_face_tone') or (rule.get('layout')=='water_reflective' and len(objects)>1):
        chunks = [material_pixels(source, dict(rule, tone=obj['color']) if rule.get('use_face_tone') else rule,
                                  [obj], cutouts, px_per_m) for obj in objects]
        box=(min(b[0] for _,b in chunks),min(b[1] for _,b in chunks),
             max(b[2] for _,b in chunks),max(b[3] for _,b in chunks))
        image=Image.new('RGBA',(box[2]-box[0],box[3]-box[1]))
        for part,b in chunks:
            image.alpha_composite(part,(b[0]-box[0],b[1]-box[1]))
    else:
        image,box=material_pixels(source,rule,objects,cutouts,px_per_m)
    row=layer_record(image,box,file,rule['name']+' · '+rule['asset'])
    if 'finish_opacity' in rule:
        row['layer_opacity']=rule['finish_opacity']
    return row


def material_tasks(cfg, geom, library, out, *, domains=None):
    tasks={};scale=cfg['dpi']/25.4*1000/cfg['scale']
    custom_palette = cfg["training"].get("custom_surface_palette", {})
    custom_roles = {"lawn": "site_base", "site": "site_base", "shade": "planting",
                    "planting": "planting", "water": "water", "stone": "paving", "sand": "warm_paving"}
    for ix,rule in enumerate(cfg['training']['surfaces']):
        if rule.get('finish_opacity')==0 or rule.get('case_flat_fill') or (not rule.get('case_role') and cfg.get('presentation') and rule.get('palette_role') in ('lawn','shade','water')):
            continue
        selected=[]
        for key in rule['groups']:
            for item in geom.get(key,[]):
                if ('locked_color' not in item and surface_selection(rule,item)
                        and (not rule.get('play_surface') or rule['play_surface'] == item.get('play_surface'))):
                    selected.append(item)
        if not selected:continue
        cutouts = list(rule.get('cutouts', []))
        overlays = ('activities','court_base','hardscape_paving','walls','wall_tops','rocks','planter_rims')
        priority = max((overlays.index(g) for g in rule['groups'] if g in overlays), default=-1)
        for group in overlays[priority+1:]:
            if group not in cutouts:
                cutouts.append(group)
        exclusions=[obj for key in cutouts for obj in geom.get(key,[])]
        if rule.get('play_surface'):
            exclusions.extend(obj for obj in geom.get('activities', []) if obj.get('play_surface') in ('sandpit','splash_pad'))
        exclusions.extend(obj for key in rule['groups'] for obj in geom.get(key, []) if 'locked_color' in obj)
        if domains and 'finish_opacity' in rule:
            domain = 'water' if rule['palette_role']=='water' else 'lawn'
            faces, barriers = domains[domain]
            allowed = {item['name'] for item in faces}
            selected = [item for item in selected if item['name'] in allowed]
            if not selected:
                continue
            exclusions = list({item['name']:item for item in [*exclusions, *barriers]}.values())
        if rule.get('original_turf_tile'):
            rule.setdefault('texture_anchor_px',list(map(round, cfg.get('map_offset', (0, 0)))))
        tone = custom_palette.get(custom_roles.get(rule.get("palette_role")))
        if tone and not rule.get("role"):
            rule = dict(rule, custom_tone=tone)
        tasks[rule['name']]=(library['materials'][rule['asset']]['path'],rule,selected,exclusions,scale,out/f'material-{ix:02d}.png')
    return tasks


def _normalize_hex_color(value, default):
    if not value:return default
    cleaned=str(value).strip().lstrip('#')
    return '#'+cleaned if len(cleaned)==6 else default


def crown_shadows(trees,frame,file,shadow_preset=None,global_light=None):
    x,y,r,b=frame; w,h=r-x,b-y
    preset=shadow_preset or {}
    cast_dx,cast_dy=(preset.get('cast_offset_ratio') or [-.34,.48])[:2]
    if global_light and global_light.get('shadow_dir'):
        sdx, sdy = global_light['shadow_dir']
        cast_reach = math.hypot(cast_dx, cast_dy) or math.hypot(-.34, .48)
        cast_dx, cast_dy = sdx * cast_reach, sdy * cast_reach
    cast_alpha=int(preset.get('cast_alpha',122))
    cast_blur=float(preset.get('cast_blur_px',1.9))
    cast_color=_normalize_hex_color(preset.get('cast_color') or preset.get('cast_color_hex'),'#303F22')
    # Single foliage-dappled cast silhouette + recessed inner under-crown grounding (no stepped rings).
    acc = np.zeros((h, w), dtype=np.float32)
    max_cap = float(min(216, max(cast_alpha, round(cast_alpha * 1.22))))
    stamp_cache = {}
    for t in trees:
        stamp_path = t['stamp']
        cached = stamp_cache.get(stamp_path)
        if cached is None:
            with Image.open(stamp_path) as im:
                rgba_im = im.convert('RGBA')
                rgba = np.asarray(rgba_im, dtype=np.float32)
            alpha = rgba[..., 3] / 255.0
            luma = (0.299 * rgba[..., 0] + 0.587 * rgba[..., 1] + 0.114 * rgba[..., 2]) / 255.0
            # Dense interior foliage blocks more sunlight; airy outer leaf tips let dappled light pass.
            dapple = 0.76 + 0.24 * np.clip((0.72 - luma) / 0.45, 0.0, 1.0)
            occ = (alpha * dapple).astype(np.float32)
            sh0, sw0 = occ.shape
            iw, ih = max(4, round(sw0 * 0.76)), max(4, round(sh0 * 0.76))
            inner_im = Image.fromarray(np.clip(np.rint(occ * 255.0), 0, 255).astype(np.uint8), 'L')
            inner_im = inner_im.resize((iw, ih), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(1.2))
            inner = np.asarray(inner_im, dtype=np.float32) / 255.0
            cached = (occ, inner)
            stamp_cache[stamp_path] = cached
        occ, inner = cached
        sh, sw = occ.shape
        ih, iw = inner.shape
        rr = t['r'] * t.get('symbol_scale', 1.0)
        strength = t.get('shadow_strength', 1.0) * t.get('layer_opacity', 255) / 255.0
        base_val = min(230.0, cast_alpha * strength)
        left0 = t['left'] - x
        top0 = t['top'] - y
        cast_l = left0 + round(rr * cast_dx)
        cast_t = top0 + round(rr * cast_dy)
        inner_l = left0 + (sw - iw) // 2 + round(rr * cast_dx * 0.28)
        inner_t = top0 + (sh - ih) // 2 + round(rr * cast_dy * 0.28)
        bx0 = max(0, min(cast_l, inner_l))
        by0 = max(0, min(cast_t, inner_t))
        bx1 = min(w, max(cast_l + sw, inner_l + iw))
        by1 = min(h, max(cast_t + sh, inner_t + ih))
        if bx0 >= bx1 or by0 >= by1:
            continue
        local = np.zeros((by1 - by0, bx1 - bx0), dtype=np.float32)
        cl, ct = max(bx0, cast_l), max(by0, cast_t)
        cr, cb = min(bx1, cast_l + sw), min(by1, cast_t + sh)
        if cl < cr and ct < cb:
            local[ct - by0:cb - by0, cl - bx0:cr - bx0] = occ[ct - cast_t:cb - cast_t, cl - cast_l:cr - cast_l] * (base_val * 0.94)
        il, it = max(bx0, inner_l), max(by0, inner_t)
        ir, ib = min(bx1, inner_l + iw), min(by1, inner_t + ih)
        if il < ir and it < ib:
            dst = local[it - by0:ib - by0, il - bx0:ir - bx0]
            core = inner[it - inner_t:ib - inner_t, il - inner_l:ir - inner_l] * (base_val * 0.26)
            # Softly ground the shaded belly directly under the canopy without creating an outer step.
            dst[:] = np.minimum(base_val * 1.12, dst + core * (dst > 1.0))
        region = acc[by0:by1, bx0:bx1]
        # Physical shadow union with subtle skylight occlusion where canopies overlap in groves.
        acc[by0:by1, bx0:bx1] = np.minimum(max_cap, np.maximum(region, local) + 0.14 * np.minimum(region, local))

    raw_mask = Image.fromarray(np.clip(np.rint(acc), 0, 255).astype(np.uint8), 'L')
    core_blur = max(0.55, min(cast_blur * 0.45, 0.95))
    penumbra_blur = max(1.00, min(cast_blur * 0.85, 1.65))
    crisp = np.asarray(raw_mask.filter(ImageFilter.GaussianBlur(core_blur)), dtype=np.float32)
    soft = np.asarray(raw_mask.filter(ImageFilter.GaussianBlur(penumbra_blur)), dtype=np.float32)
    final_alpha = Image.fromarray(np.clip(np.rint(0.78 * crisp + 0.22 * soft), 0, 255).astype(np.uint8), 'L')
    shadow_im = Image.new('RGBA', (w, h), cast_color)
    shadow_im.putalpha(final_alpha)
    record = layer_record(shadow_im,frame,file,'树冠疏密投影 · 素材透明通道')
    record['blend_mode'] = preset.get('blend_mode', 'multiply')
    return record

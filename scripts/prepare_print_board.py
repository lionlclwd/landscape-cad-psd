"""Prepare a registered A3 landscape board from a reviewed CAD job and project brief."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import shutil
import sys
import time
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from copy import deepcopy
from itertools import groupby
from pathlib import Path

import ezdxf
import numpy as np
from ezdxf import path as cadpath
from PIL import Image, ImageChops, ImageDraw, ImageFont
from shapely import make_valid
from shapely.geometry import LineString, Point, Polygon, box as box_polygon
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree
from _io_utils import configure_utf8_stdio
from cache_io import atomic_json_write, cached_result
from trained_plan_assets import CROWN_OPTIONS, bind_crowns, rendered_crown, crown_shadows, crown_worker, material_tasks, material_worker, resolve_library
from planting_design import SEASON_NAMES, TIERS, assign_retained_species, design_planting, palette_crowns, project_settings, visible_crowns
from trained_plan_assets import displayed_crown
from style_asset_cases import apply_case, select_case
from custom_style_preset import KIND as CUSTOM_PRESET_KIND, apply_custom_overrides, validate_custom_preset
from hardscape import FACILITIES
from landscape_elements import GROUND_ELEMENTS, GROUND_OBSTACLES
from style_atmosphere import build_style_atmosphere
from site_details import bind_stone_finishes, collect_site_details, fill_reviewed_gaps, line_parts, prepare_facilities
from road_context import build_road_context, read_road_sources
from board_style import color_geometry, linework_color, mix, paint_settings, resolve_court_palette
from activity_palettes import activity_kind
from play_surfaces import add_pool_sample, play_texture_layers
from site_light import build_global_lawn_lighting, effect_domains, focus_point, focus_weight, resolve_global_light
from cad_tree_composition import bind_species_symbols, describe_proposals, prepare_stems, scale_feature_trees, write_stem_schedule
from native_brush import print_brushes
from lawn_overlay import BASE_GROUP, GROUP_NAME as LAWN_OVERLAY, overlay_crop, prepare_lawn_layers
from recognize_sports_courts import recognize as recognize_sports_courts
from reference_details import GROUPS as DETAIL_GROUPS, build_details
from north_arrow import board_symbol, preset_info
from surface_finish import build_finishes, configure_finish
from visual_focus import configure_hierarchy, hierarchy_layers, lawn_legend
from surface_profiles import finish_info


GROUP = dict(paper='纸面', context='测绘参照', water_context='规划水域 · 裁切参照', underlay='周边规划 · CAD 参照', site='项目范围', fields='地块底色 · 表现',
             parking='停车区 · 依边线着色', paving='铺装 · CAD 填充', landscape='景观设施 · CAD 填充',
             planting='种植 · CAD 填充', extra='设施与种植 · CAD 闭合线', zones='分区框 · 核查用',
             surface='地表材质 · 项目图库', lines='总平线稿 · 轮廓与设施', court_base='球场面层 · 嵌套 CAD 填充', court_lines='球场标线 · 按场可编辑', shade='树冠投影', trees='乔木 · 原素材单株编辑',
             track_edging='绿道跑道 · 白色收边',
             activities='运动与儿童活动区 · 按分区编辑',
             ground='方案地被 · 可编辑色块', high='方案乔木 · 高层', mid='方案乔木 · 中层', low='方案乔木 · 低层',
             walls='景墙与挡墙 · 平面轮廓', wall_tops='墙顶与压顶', hardscape_paving='石材铺地',
             rocks='置石 · 平面轮廓', sign_graphics='标识 · CAD 图形', planter_rims='树池 · 池缘',
             detail_lines='地形与小品 · CAD 原线', finish='同套质感 · 草坪与水面', light='地表明暗 · 按对象编辑', details='节点放大', layout='图例与图纸编排', text='图名与标注 · 可编辑文字')
GROUP.update(DETAIL_GROUPS, atmosphere='夜景氛围 · 暖光与节点')
GROUP.update(focus='视觉焦点 · 主景与陪景', shrubs='灌丛明暗 · 主景与陪景', surroundings='场外弱化 · 项目界线以外')
GROUP.update({role: style[0] + ' · CAD 原轮廓' for role, style in {**FACILITIES, **GROUND_ELEMENTS}.items()})
GROUP['facility_shadows']='建构筑物 · 可编辑投影'
GROUP['branches']='意向树冠 · 原板白枝'
GROUP['play_textures']='儿童场地 · 肌理'
GROUP.update(road_context='周边道路 · 规划红线范围',road_survey='周边道路 · 测绘交通线')

FACE_ORDER = ('water_context','underlay','road_context','road_survey','site','fields','parking','paving','landscape','planting',
              'extra','activities','court_base','hardscape_paving','walls','wall_tops','rocks','planter_rims')
OUTLINE_LAYER = '地类与构筑物轮廓'


def read(file):
    return json.loads(Path(file).read_text('utf-8-sig'))


def proof_compression(job, work):
    count = int(bool(job.get('before'))) + sum(1 for key in job if key.endswith('_proof') and job[key])
    raw_bytes = math.prod(job['size']) * 4 * count
    return 0 if count and shutil.disk_usage(work).free >= 2 * raw_bytes + 2**30 else 1


def write(file, value):
    Path(file).write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')), 'utf8')


def sha(file):
    with Path(file).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def rectangle(name, x, y, w, h, color):
    return dict(name=name, loops=[[[x,y],[x+w,y],[x+w,y+h],[x,y+h]]], color=color)


def disc(name, x, y, radius, color):
    return dict(name=name, loops=[[[x+radius*math.cos(i*math.tau/48),y+radius*math.sin(i*math.tau/48)]
                                  for i in range(48)]], color=color)


def color_mask(loops, box):
    left,top,right,bottom = box
    size = (right-left,bottom-top)
    shape = Image.new('1', size)
    for ring in loops:
        part = Image.new('1',size)
        ImageDraw.Draw(part).polygon([(x-left,y-top) for x,y in ring],fill=1)
        shape = ImageChops.logical_xor(shape,part)
    return shape.convert('L')


def int_bounds(loops):
    pts = np.concatenate([np.asarray(r,dtype=float) for r in loops]); small=pts.min(axis=0); large=pts.max(axis=0)
    return (math.floor(small[0])-1,math.floor(small[1])-1,math.ceil(large[0])+2,math.ceil(large[1])+2)


def store_crop(image, dest, name, dx=0, dy=0):
    bounds = image.getbbox()
    if bounds is None: return None
    im = image.crop(bounds); im.save(dest,compress_level=1)
    return dict(name=name,file=str(dest),left=bounds[0]+dx,top=bounds[1]+dy)


def _clean_hex(value):
    if not value:return None
    cleaned=str(value).strip().lstrip('#').upper()
    if len(cleaned)==6 and all(c in '0123456789ABCDEF' for c in cleaned):
        return cleaned
    return None


def apply_style_recipe(cfg, recipe_path):
    """Overlay a select_landscape_style.py replication recipe onto a project brief without altering CAD geometry."""
    raw=recipe_path if isinstance(recipe_path,dict) else read(recipe_path)
    custom = None
    if isinstance(raw, dict) and (raw.get("kind") == CUSTOM_PRESET_KIND or "base_style" in raw):
        custom = validate_custom_preset(raw)
        raw = named_recipe(None, custom["base_style"], brand_colors=custom["palette"])
    recipe=raw.get('replication_recipe') if isinstance(raw,dict) and 'replication_recipe' in raw else raw
    if not isinstance(recipe,dict):
        raise ValueError('Invalid style recipe JSON: '+str(recipe_path))
    recipe=deepcopy(recipe)
    updated=deepcopy(cfg)
    palette_overrides={}
    training=updated.setdefault('training',{})
    owner = (recipe.get('axis_composition') or {}).get('render_medium') or recipe.get('base_profile_id') or recipe.get('style_id')
    if owner:
        training['profile']=owner
        requested_case=recipe.get('asset_case_override',recipe.get('asset_case')) or training.get('asset_case')
        selection=select_case(owner,updated.get('scale'),requested_case)
        active_palette = recipe.get('target_palette') or {}
        legacy_reference_palette = any(
            isinstance(entry, dict) and ('reference_ratio' in entry or entry.get('source') == 'reference_image')
            for entry in active_palette.values()
        )
        if legacy_reference_palette or (selection['case']=='native' and recipe.get('source_case')):
            aesthetic = recipe.get('aesthetic_system') or {}
            constraints = aesthetic.get('hard_constraints') or {}
            axes = aesthetic.get('decision_axes') or {}
            from aesthetic_system import parse_forbidden_colors
            rebuilt = named_recipe(
                None, owner, requested_strategy=axes.get('color_strategy'),
                secondary_strategy=axes.get('secondary_strategy'),
                brand_colors=constraints.get('brand_colors'),
                forbidden_colors=parse_forbidden_colors(constraints.get('forbidden_colors')),
            )
            for key in ('source_case', 'source_case_swatches', 'preset_palette'):
                recipe.pop(key, None)
            recipe.update(rebuilt)
        from style_asset_cases import bind_source_case_recipe
        bind_source_case_recipe(recipe,selection)
        if selection['case']!='native':
            training.pop('crown_treatment',None)
        training.update(small_crowns=selection['small_crowns'],large_crowns=selection['large_crowns'],
                        focal_crowns=[],asset_case=selection['case'])
    if custom:
        apply_custom_overrides(recipe, custom)
        training["custom_surface_palette"] = custom["palette"]
        training['custom_shadow'] = custom['shadow']
    palette=recipe.get('target_palette') or {}
    for rec_key,cfg_key in [('paper_bg_hex','solid'),('site_base_hex','sites'),('planting_hex','planting')]:
        entry=palette.get(rec_key)
        raw_hex=entry.get('active_hex') if isinstance(entry,dict) else entry
        cleaned=_clean_hex(raw_hex)
        if cleaned:
            updated[cfg_key]=cleaned
            palette_overrides[cfg_key]=cleaned
    if recipe.get('shadow_preset'):
        training['shadow_preset']=dict(recipe['shadow_preset'])
    line_scale=None if recipe.get('source_case') else recipe.get('linework_weight_scale',(recipe.get('shadow_and_linework') or {}).get('linework_weight_scale'))
    if custom and "linework_scale" in custom:
        line_scale = custom["linework_scale"]
    if isinstance(line_scale,(int,float)) and 0.4<=float(line_scale)<=2.5:
        for key,style in list(updated.get('line_styles',{}).items()):
            if isinstance(style,list) and len(style)>=2:
                updated['line_styles'][key]=[style[0],round(float(style[1])*float(line_scale),3)]
    plant_roles=recipe.get('plant_roles') or {}
    softened=plant_roles.get('softened_realistic_crowns')
    if recipe.get('source_case'):
        training.pop('crown_treatment',None)
    elif isinstance(softened,dict) and (softened.get('desaturate') or softened.get('opacity') is not None):
        training['crown_treatment']=dict(
            desaturate=float(softened.get('desaturate',0.0) or 0.0),
            opacity=float(softened.get('opacity',1.0) if softened.get('opacity') is not None else 1.0),
        )
    elif isinstance(recipe.get('crown_treatment'),dict):
        training['crown_treatment']=dict(recipe['crown_treatment'])
    elif owner=='luminous-nightscape' or (owner and selection['id']=='native/night'):
        training['crown_treatment']=dict(
            night_darken=0.42,
            desaturate=0.14,
            tint_hex='162B2B',
            tint_strength=0.20,
            rim_glow_hex='F5C76B',
        )
    summary=dict(
        north_arrow=preset_info(owner) if owner else None,
        surface_finish=finish_info(owner) if owner else None,
        asset_case=training.get('asset_case'),
        source_file=None if isinstance(recipe_path,dict) else str(Path(recipe_path).resolve()),
        style_id=recipe.get('base_profile_id') or recipe.get('style_id'),
        style_name=recipe.get('base_profile_name') or recipe.get('style_name'),
        source_case=recipe.get('source_case'),
        source_case_swatches=recipe.get('source_case_swatches'),
        fusion_mode=recipe.get('fusion_mode'),
        axis_composition=recipe.get('axis_composition'),
        palette_overrides=palette_overrides,
        shadow_preset=training.get('shadow_preset'),
        crown_treatment=training.get('crown_treatment'),
        linework_weight_scale=line_scale,
        aesthetic_system=recipe.get('aesthetic_system'),
    )
    if custom:
        summary.update(preset_id=custom["id"], preset_name=custom["name"], custom_preset=custom)
    if updated.get('presentation') or (palette and 'solid' in cfg and 'sites' in cfg and 'planting' in cfg):
        paint_settings(updated,recipe)
        if updated.get('paint') and recipe.get('surface_palette_overrides'):
            updated['paint']['surface_palette_overrides']=recipe['surface_palette_overrides']
    return updated,summary


def named_recipe(brief, style, **options):
    from select_landscape_style import build_replication_recipe, load_profiles, match_styles
    local_profiles = brief.parent / 'style-profiles.json' if brief else None
    profiles=load_profiles(local_profiles if local_profiles and local_profiles.is_file()
                           else Path(__file__).resolve().parents[1] / 'references/style-profiles.json')
    matches=[dict(id=p['id'],score=10) for p in profiles['profiles']
             if style in (p['id'],p['name']) or style in p.get('aliases',[])]
    if not matches:
        matches=match_styles(style,profiles)
    if not matches:
        raise ValueError('Unknown style. Select a profile ID/name or use a reviewed reference recipe.')
    return build_replication_recipe(profiles,matches,[],[],None,None,style_text=style,**options)


def bind_board_case(cfg, settings, recipe):
    training=cfg['training']
    explicit_case=training.get('asset_case') or (recipe or {}).get('asset_case')
    presentation=cfg.get('presentation') or {}
    method=presentation.get('surface_method','native_brush' if presentation.get('lawn_overlay') else 'case')
    source_design=bool(settings and settings.get('use_project_tree_reference') and not settings.get('asset_case')
                       and not recipe and presentation.get('reference_crowns',{}).get('format')=='reference_psd')
    brush_surfaces=(method=='native_brush'
                    and (settings is None or source_design) and not explicit_case)
    # Bind named styles to the complete, source-backed CASE for their print scale.
    selection=(settings['style_palette']['asset_case'] if settings else
               select_case(training['profile'],cfg['scale'],explicit_case))
    if brush_surfaces:
        family=presentation.get('reference_crowns') if not recipe else None
        focal=[]
        if family:
            regular=family['regular']
            focal=family['focal']
            if 'focal_handles' in family:
                training['focal_tree_handles']=family['focal_handles']
            selection=dict(profile=training['profile'],case='reference',id='reference/'+family['source_sha256'][:12],
                           source=family['source'],source_sha256=family['source_sha256'],small_crowns=regular,
                           large_crowns=regular,allowed=list(dict.fromkeys(regular+focal)),roles={})
            if family.get('format') in ('plant_pack','reference_psd'):
                selection['format']=family['format']
                selection['preserve_orientation']=family.get('preserve_orientation',False)
                if 'lawn_overlay' in presentation:
                    presentation['lawn_overlay']['catalog']=family.get('catalog',family['source'])
                    if 'tile_width_m' in family:
                        presentation['lawn_overlay']['tile_width_m']=family['tile_width_m']
                for rule in training['surfaces']:
                    replacement=family.get('surface_assets',{}).get(rule.get('palette_role'))
                    if replacement:
                        rule['asset']=replacement
                        if family.get('format')=='reference_psd':
                            rule['reflect_edges']=True
                training['shadow_preset']={**training.get('shadow_preset',{}),**family.get('shadow_preset',{})}
            if family.get('format')=='reference_psd':
                selection.update(catalog=family['catalog'],catalog_sha256=family['catalog_sha256'],ground_samples=family['ground_samples'])
                selection['allowed']=list(dict.fromkeys(selection['allowed']+list(family['species_symbols'].values())))
                if source_design:
                    palette=settings['style_palette']
                    for key in ('scale_catalog','scale_catalog_sha256','case_rules_sha256','ground_sources'):
                        palette.pop(key,None)
                    palette.update(name='现代公园原板',asset_case=selection,small_crowns=regular,
                                   large_crowns=regular,accent_crowns=focal,profile_crowns=selection['allowed'],
                                   autumn_accents=[],swatches=family['ground_colors'])
                    settings['seasonal_bindings'][settings['season']]={**family['species_symbols'],
                        **settings['seasonal_bindings'].get(settings['season'],{})}
        # The reference board or the named style supplies the trees; its opaque swatches would cover the brush passes.
        training.update(asset_selection=selection,small_crowns=selection['small_crowns'],
                        large_crowns=selection['large_crowns'],focal_crowns=focal)
    else:
        apply_case(training,selection)
    return brush_surfaces


def registered_scene(cfg, source, args):
    """Reuse only style-independent geometry; a final audit still opens the original DXF."""
    cache_dir=args.cad_cache
    def extract():
        return geometry(cfg,source,args.dxf,include_details=True)
    if not cache_dir:
        return extract(),False
    import shapely
    key_parts=[source['source_dxf_sha256'],sha(args.source_job),sha(args.brief),ezdxf.__version__,shapely.__version__]
    key_parts.extend(sha(Path(__file__).with_name(n)) for n in ('prepare_print_board.py','site_details.py','hardscape.py','landscape_elements.py','road_context.py','recognize_sports_courts.py','cad_scope.py'))
    key=hashlib.sha256('|'.join(key_parts).encode()).hexdigest()
    cache_dir.mkdir(parents=True,exist_ok=True)
    file=cache_dir/(key+'.cad')
    def load():
        with file.open('rb') as stream:
            expected=stream.readline(65).strip()
            data=stream.read()
        if hashlib.sha256(data).hexdigest().encode('ascii') != expected:
            raise ValueError('CAD cache checksum mismatch')
        geom,trees,lines,controls,ledger,courts,details,specs=json.loads(data)
        factor=cfg['dpi']/25.4*1000/cfg['scale']/source['cad_to_pixel'][0][0]
        ox,oy=cfg['map_offset']
        def sheet(point):
            return [round(ox+factor*point[0],5),round(oy+factor*point[1],5)]
        return geom,trees,lines,controls,ledger,sheet,courts,details,specs

    def build():
        scene=extract()
        data=json.dumps(scene[:5]+scene[6:],ensure_ascii=False,separators=(',',':')).encode('utf8')
        with tempfile.NamedTemporaryFile(dir=cache_dir,delete=False) as temp:
            temp.write(hashlib.sha256(data).hexdigest().encode()+b'\n'+data)
        os.replace(temp.name,file)
        return scene

    return cached_result(file, load, build)


def build_outer_union_shell(polygons, close_px=0.0):
    """Union site and extension polygons, close narrow drafting seam canyons, and keep outer exterior rings only."""
    valid=[make_valid(p).buffer(0) for p in polygons if p is not None and not p.is_empty]
    if not valid:return None
    if close_px and float(close_px)>0:
        buf=float(close_px)
        merged=unary_union([p.buffer(buf,join_style=2) for p in valid]).buffer(-buf,join_style=2)
    else:
        merged=unary_union(valid).buffer(0)
    parts=_flatten_polygons(merged)
    if not parts:return None
    shells=[Polygon(p.exterior) for p in parts if len(p.exterior.coords)>=4]
    return unary_union(shells).buffer(0) if shells else None


def snap_bridge_network(lines, boundary_lines, snap_tol_px=3.0):
    """Connect open endpoints within (0, snap_tol_px] to the closest other segment for clean closed-face derivation."""
    all_lines=[ln for ln in list(lines)+list(boundary_lines) if ln is not None and not ln.is_empty]
    tol=float(snap_tol_px or 0.0)
    if tol<=0.0 or len(all_lines)<2:
        return all_lines,0
    tree=STRtree(all_lines)
    bridges=[]
    for idx,ln in enumerate(all_lines):
        cs=list(ln.coords)
        if len(cs)<2 or math.dist(cs[0],cs[-1])<0.05:
            continue
        for pt in (cs[0],cs[-1]):
            p_obj=Point(pt)
            best_d=tol+1e-6
            best_target=None
            for j in tree.query(p_obj.buffer(tol)):
                if int(j)==idx:continue
                other=all_lines[int(j)]
                d=other.distance(p_obj)
                if d<best_d:
                    best_d=d
                    if d==0.0:
                        best_target=None
                        break
                    proj=other.interpolate(other.project(p_obj))
                    best_target=(proj.x,proj.y)
            if best_target is not None and 0.0<best_d<=tol:
                bridges.append(LineString([pt,best_target]))
    return all_lines+bridges,len(bridges)


def lines_asset(task):
    name, specs, frame, dest = task
    x0,y0,x1,y1 = frame; aa=2
    w,h = x1-x0,y1-y0
    mask = Image.new('L',(w*aa,h*aa)); pen=ImageDraw.Draw(mask); output=Image.new('RGBA',(w,h))
    for tint, strokes in groupby(specs, key=lambda s:s[0]):
        mask.paste(0,(0,0,*mask.size))
        for _,width,polylines in strokes:
            for line in polylines:
                pen.line([((x-x0)*aa,(y-y0)*aa) for x,y in line],fill=255,width=max(1,round(width*aa)),joint='curve')
        part = Image.new('RGBA',output.size,tint); part.putalpha(mask.resize(output.size,Image.Resampling.LANCZOS)); output.alpha_composite(part)
    return store_crop(output,Path(dest),name,x0,y0)


def visible_face_edges(geom, frame):
    # Stroke the visible part of each boundary. Clipping the line itself avoids drawing a page-frame edge.
    view = box_polygon(*frame).buffer(-.05, join_style='mitre')
    cover = Polygon()
    edges = []
    for key in reversed(FACE_ORDER + ('ground', *GROUND_ELEMENTS, *FACILITIES)):
        if key=='road_survey':
            continue
        shapes = [_loops_to_polygon(row['loops']).buffer(0) for row in geom.get(key, ())]
        if key in ('site', 'underlay', 'water_context') and shapes:
            shapes = [unary_union(shapes)]
        for index in reversed(range(len(shapes))):
            shape = shapes[index]
            if shape.is_empty:
                continue
            edge = shape.boundary.intersection(view).difference(cover)
            edges.extend(line_parts(edge))
            if key == 'landscape_steps':
                for points in geom[key][index].get('tread_lines', ()):
                    edges.extend(line_parts(LineString(points).intersection(view).difference(cover)))
            cover = cover.union(shape)
    return edges


def geometry(cfg, source, dxf, *, include_details=False):
    doc=ezdxf.readfile(dxf); sx,_,tx=source['cad_to_pixel'][0]; _,sy,ty=source['cad_to_pixel'][1]
    def src(p): return [round(sx*p[0]+tx,4),round(sy*p[1]+ty,4)]
    factor=cfg['dpi']/25.4*1000/cfg['scale']/sx; ox,oy=cfg['map_offset']
    def sheet(p): return [round(ox+factor*p[0],5),round(oy+factor*p[1],5)]
    def coords(entity,tolerance=.025): return [src(p) for p in cadpath.make_path(entity).flattening(tolerance,segments=4)]
    geom={}; lines={key:[] for key in cfg['line_styles']}; polygon_lines=[]; ledger=[]
    def add(group,name,rings,hexcolor,ident=None):
        item=dict(name=name,loops=[[sheet(p) for p in ring] for ring in rings],color=hexcolor)
        geom.setdefault(group,[]).append(item)
        if ident:ledger.append(dict(group=group,name=name,handle=ident))
    for obj in source['objects']:
        group=obj['group']; key=obj['handle']; pattern=obj.get('pattern','')
        fallback={'site':cfg['sites'],'zones':'BD7874','planting':cfg['planting'],'landscape':cfg['landscape'],'paving':'D6C9AC'}[group]
        add(group,key+' '+(pattern or obj['source_layer']),obj['loops'],cfg['object_colors'].get(key,cfg['patterns'].get(pattern,fallback)),key)
        geom[group][-1]['source_layer'] = obj['source_layer']
        if 'play_label' in obj:
            geom[group][-1]['play_label'] = obj['play_label']
    for group,entities in [('extra',cfg.get('closed_entities',[])),('underlay',cfg.get('underlay_entities',[]))]:
        for key,layer,name,tint in entities:
            e=doc.entitydb[key]
            if e.dxftype()!='LWPOLYLINE' or not e.closed or e.dxf.layer!=layer: raise ValueError('Unverified closed entity '+key)
            layer_state = doc.layers.get(layer)
            if (group == 'extra' and activity_kind(name + ' ' + layer)
                    and (layer_state.is_off() or layer_state.is_frozen() or e.dxf.get('invisible', 0))):
                continue
            add(group,key+' '+name,[coords(e, .002)[:-1]],tint,key)
            geom[group][-1]['source_layer'] = layer
    site_extension_polys=[]
    for key,layer,name,tint in cfg.get('site_extension_entities',[]):
        e=doc.entitydb[key]
        if e.dxftype()!='LWPOLYLINE' or not e.closed or e.dxf.layer!=layer: raise ValueError('Unverified site extension entity '+key)
        ring=coords(e, .002)[:-1]
        site_extension_polys.append(Polygon(ring))
        add('site',key+' '+name,[ring],tint or cfg['sites'],key)
    site_src_polys=[Polygon(ring) for obj in source['objects'] if obj['group']=='site' for ring in obj['loops'] if len(ring)>=3]+site_extension_polys
    outer_union_shell=None
    if cfg.get('site_base_mode')=='outer_union' or cfg.get('faces_boundary_mode')=='outer_union':
        close_px=cfg.get('site_union_close_px',cfg.get('faces_union_close_px',0.0))
        outer_union_shell=build_outer_union_shell(site_src_polys,close_px=close_px)
    if cfg.get('site_base_mode')=='outer_union' and outer_union_shell is not None:
        shell_rings=[list(p.exterior.coords)[:-1] for p in _flatten_polygons(outer_union_shell)]
        if shell_rings:
            shell_item=dict(name='有效用地外轮廓底色',loops=[[sheet(p) for p in ring] for ring in shell_rings],color=cfg['sites'])
            geom.setdefault('site',[]).insert(0,shell_item)
    frame=cfg['map_frame'];view=box_polygon((frame[0]-ox)/factor,(frame[1]-oy)/factor,(frame[2]-ox)/factor,(frame[3]-oy)/factor)
    for key,layer,label,tint in cfg.get('clipped_context',[]):
        e=doc.entitydb[key]
        if e.dxf.layer!=layer or not e.closed:raise ValueError('Invalid clipped context '+key)
        clipped=Polygon(coords(e)).intersection(view)
        for index,polygon in enumerate([clipped] if clipped.geom_type=='Polygon' else clipped.geoms):
            add('water_context',key+' '+label+' '+str(index+1),[list(polygon.exterior.coords)[:-1]]+[list(h.coords)[:-1] for h in polygon.interiors],tint)
    court_occurrences=[]
    def leaves(insert, ancestry=()):
        for part in insert.virtual_entities():
            raw=part.source_of_copy
            original=(raw.dxf.handle if raw is not None else None)
            chain=ancestry+(original or part.dxftype(),)
            if part.dxftype()=='INSERT':yield from leaves(part,chain)
            else:yield part,chain
    for spec in cfg.get('court_occurrences',[]):
        ref=doc.entitydb[spec['insert']];base=[];strokes=[];occurrences=[];frame_ref=doc.entitydb[spec['frame']];frame_poly=Polygon(coords(frame_ref))
        for ent,ancestry in leaves(ref):
            layer=ent.dxf.layer
            if doc.layers.get(layer).is_off() or doc.layers.get(layer).is_frozen() or ent.dxf.get('invisible',0):continue
            if ent.dxftype()=='HATCH' and layer==spec['surface_layer']:
                for boundary in ent.paths.rendering_paths(ent.dxf.hatch_style):
                    p=cadpath.from_hatch_boundary_path(boundary,ent.ocs(),elevation=ent.dxf.elevation.z)
                    ring=[src(v) for v in p.flattening(.012,segments=6)];base.append(ring[:-1] if ring[0]==ring[-1] else ring)
            if layer!=spec['marking_layer'] or ent.dxftype() not in ('LINE','LWPOLYLINE','POLYLINE','ARC','CIRCLE'):continue
            pts=coords(ent,.004);line=LineString(pts)
            if not frame_poly.buffer(.5).covers(line):raise ValueError('Court lines outside parent '+spec['insert'])
            strokes.append(line);occurrences.append(dict(chain=list(ancestry),points=[sheet(p) for p in pts]))
        if len(strokes)!=spec['marking_count'] or not base:raise ValueError('Court block geometry changed '+spec['insert'])
        add('court_base',spec['insert']+' '+spec['sport']+'塑胶面',base,spec['surface_color'])
        # Drawing linework is widened for A3 legibility. The saved paths retain the exact centerlines.
        joined=unary_union([ln.buffer(.5*spec['graphic_width_m']*sx,cap_style='flat',join_style='mitre') for ln in strokes]);rings=[]
        for poly in ([joined] if joined.geom_type=='Polygon' else joined.geoms):
            rings.append(list(poly.exterior.coords)[:-1]);rings.extend(list(h.coords)[:-1] for h in poly.interiors)
        add('court_lines',spec['insert']+' '+spec['sport']+'标线',rings,spec['line_color'])
        court_occurrences.append(dict(insert=spec['insert'],frame=spec['frame'],sport=spec['sport'],paths=occurrences))
    if not cfg.get('court_occurrences') and cfg.get('auto_recognize_courts', True):
        try:
            frames = source['frame_handles'] if source.get('scope_to_frame') else []
            if source.get('scope_to_frame') and not frames:
                raise ValueError('Missing reviewed frame for court rendering')
            scan = recognize_sports_courts(doc, unit=source.get('units'), frame_handles=frames)
            scale_to_cad = 1.0 / (scan.get('metres_per_unit') or 1.0)
            for idx, rec in enumerate(scan.get('courts') or [], 1):
                sport_key = rec.get('type') or ''
                if not sport_key:
                    continue
                corners_m = (rec.get('playing_area') or {}).get('corners_m') or []
                if len(corners_m) < 3:
                    continue
                base_ring = [src((pt[0] * scale_to_cad, pt[1] * scale_to_cad)) for pt in corners_m]
                pal = rec.get('recommended_palette') or {}
                try:
                    pal_info = resolve_court_palette(pal.get('sport') or sport_key)
                except ValueError:
                    pal_info = {}
                inner_hex = pal_info.get('inner_court') or str(pal.get('inner_court') or '548A78').lstrip('#').upper()
                line_hex = pal_info.get('line_color') or 'FFFFFF'
                sport_label = rec.get('label') or pal_info.get('sport_cn') or sport_key
                graphic_w = float(pal_info.get('plan_graphic_width_m') or 0.14)
                court_id = f'AUTO_COURT_{idx:02d}'
                if rec['playing_area'].get('basis') != 'marking_envelope':
                    add('court_base', f'{court_id} {sport_label}场地示意', [base_ring], inner_hex)
                    geom['court_base'][-1]['sport'] = sport_key
                strokes = []
                occurrences = []
                for mk in rec.get('marks') or []:
                    pts_m = mk.get('path_m') or mk['points_m']
                    pts = [src((point[0] * scale_to_cad, point[1] * scale_to_cad)) for point in pts_m]
                    strokes.append(LineString(pts))
                    occurrences.append(dict(chain=[mk['id']], points=[sheet(point) for point in pts]))
                if strokes:
                    joined = unary_union([ln.buffer(0.5 * graphic_w * sx, cap_style='flat', join_style='mitre') for ln in strokes])
                    rings = []
                    for poly in ([joined] if joined.geom_type == 'Polygon' else joined.geoms):
                        rings.append(list(poly.exterior.coords)[:-1])
                        rings.extend(list(h.coords)[:-1] for h in poly.interiors)
                    add('court_lines', f'{court_id} {sport_label}标线', rings, line_hex)
                court_occurrences.append(dict(insert=court_id, frame=(rec.get('enclosures') or [''])[0], sport=sport_label, sport_key=sport_key,
                                              source_ids=rec['playing_area']['ids'], status=rec['status'], auto_recognized=True, paths=occurrences))
        except Exception as error:
            raise ValueError(f'Court registration failed: {error}') from error
    for row in source['line_sources']:
        name,handle=row['source_layer'],row['handle']
        if name not in lines:continue
        e=doc.entitydb[handle]; typ=e.dxftype()
        if typ=='INSERT':
            inserts=list(e.multi_insert()) if e.mcount>1 else [e]
            entities=[v for insert in inserts for v in insert.virtual_entities()]
        else: entities=[e]
        for ent in entities:
            if ent.dxftype() not in ('LWPOLYLINE','POLYLINE','LINE','ARC','CIRCLE','ELLIPSE','SPLINE'):continue
            pts=coords(ent)
            if len(pts)<2:continue
            lines[name].append([sheet(p) for p in pts])
            if name in ('YYY景观','YYY铺装') and typ not in ('INSERT','CIRCLE'): polygon_lines.append(LineString(pts))
    if cfg.get('faces'):
        face_network=list(polygon_lines)
        boundary_lines=[]
        if cfg.get('faces_boundary_mode')=='outer_union' and outer_union_shell is not None:
            boundary_lines=[LineString(list(p.exterior.coords)) for p in _flatten_polygons(outer_union_shell)]
        elif cfg.get('faces_include_site_boundary', False):
            for obj in source['objects']:
                if obj['group']!='site':continue
                for ring in obj['loops']:
                    if len(ring)>=3:
                        closed_ring=list(ring)+([ring[0]] if ring[0]!=ring[-1] else [])
                        boundary_lines.append(LineString(closed_ring))
            for poly in site_extension_polys:
                boundary_lines.append(LineString(list(poly.exterior.coords)))
        snap_tol=float(cfg.get('faces_snap_tol_px',0.0) or 0.0)
        if snap_tol>0.0:
            merged_net,_=snap_bridge_network(face_network,boundary_lines,snap_tol_px=snap_tol)
        else:
            merged_net=face_network+boundary_lines
        faces=list(polygonize(unary_union(merged_net)))
        if cfg.get('faces_boundary_mode')=='outer_union' and outer_union_shell is not None:
            faces=[f for f in faces if outer_union_shell.contains(f.representative_point())]
        for record in cfg['faces']:
            pt=Point(record['seed_px']); pool=[f for f in faces if f.contains(pt)]
            if len(pool)!=1 or abs(pool[0].area/sx**2-record['area_m2'])>max(2,record['area_m2']*.005):raise ValueError('Face seed/area changed: '+record['id'])
            face=pool[0]; rings=[list(face.exterior.coords)[:-1]]+[list(hole.coords)[:-1] for hole in face.interiors]
            add('fields',record['id']+' '+record['name'],rings,record['color'])
    for key,a,b,name,tint in cfg.get('between_edges',[]):
        aa=coords(doc.entitydb[a]); bb=coords(doc.entitydb[b]);
        if math.dist(aa[-1],bb[-1])<math.dist(aa[-1],bb[0]):bb=bb[::-1]
        ring=aa+bb
        if not Polygon(ring).is_valid: raise ValueError('Overlapping derived parking strip: '+key)
        add('parking',key+' '+name+' '+a+'-'+b,[ring],tint)
    trees=[dict(handle=t['handle'],center=sheet(t['center']),r=t['r']*factor) for t in source['trees']]
    if len({t['handle'] for t in trees})!=len(trees):raise ValueError('Duplicate tree IDs')
    controls=[]
    for key in cfg['control_dims']:
        e=doc.entitydb[key]
        if e.dxftype()!='DIMENSION' or e.dxf.get('text','') not in ('','<>'):raise ValueError('Overridden or invalid dimension '+key)
        a,b=sheet(src(e.dxf.defpoint2)),sheet(src(e.dxf.defpoint3));length=math.dist(a,b)/factor/sx
        if abs(e.dxf.actual_measurement-length)>.001:raise ValueError('Independent dimension mismatch '+key)
        controls.append(dict(handle=key,metres=length,pixels=[a,b]))
    for label in cfg.get('labels',[]):
        e=doc.entitydb[label['handle']]
        if e.dxf.layer!=label['source_layer'] or ''.join(e.plain_text().split())!=label['text']:raise ValueError('CAD label changed: '+label['handle'])
    gaps = fill_reviewed_gaps(cfg, geom, lines, sheet, _loops_to_polygon)
    details, detail_specs = collect_site_details(doc, cfg, trees, geom, lambda p: sheet(src(p)), _loops_to_polygon)
    details['paving_gaps'] = gaps
    if road_spec:=cfg.get('road_context'):
        road_geom,details['road_context']=build_road_context(road_spec,read_road_sources(doc,road_spec),
            lambda point: sheet(src(point)),frame,factor*sx,geom)
        geom.update(road_geom)
    base = (geom,trees,lines,controls,ledger,sheet,court_occurrences)
    return (*base, details, detail_specs) if include_details else base


def composite_region(layers, box, zoom):
    """Render this viewport at detail resolution, including original-size tree artwork."""
    x,y,r,b=box; size=((r-x)*zoom,(b-y)*zoom); image=Image.new('RGBA',size,'white')
    for layer in layers:
        if layer.get('hidden'):continue
        for item in layer['children']:
            if item.get('hidden'):continue
            if 'loops' in item:
                left,top,right,bottom=int_bounds(item['loops'])
                if right<x or left>r or bottom<y or top>b:continue
                if left<=x and right>=r and top<=y and bottom>=b and layer['name']==GROUP['paper']:
                    image.paste('#'+item['color'],(0,0,*size));continue
                rings=[[[(xx-x)*zoom,(yy-y)*zoom] for xx,yy in ring] for ring in item['loops']]
                mask=color_mask(rings,(0,0,*size))
                if 'layer_opacity' in item:
                    opacity = item['layer_opacity']
                    mask = mask.point(lambda value: (value * opacity + 127) // 255)
                blend=item.get('blend_mode')
                if blend in ('multiply','screen'):
                    fill=Image.new('RGB',size,'#'+item['color'])
                    base_rgb=image.convert('RGB')
                    blended=(ImageChops.multiply(base_rgb,fill) if blend=='multiply'
                             else ImageChops.screen(base_rgb,fill))
                    image.paste(blended,(0,0,*size),mask)
                else:
                    image.paste('#'+item['color'],(0,0,*size),mask)
            else:
                lx,ly=item['left'],item['top']
                if 'master' in item:
                    side=item['diameter']
                    if lx+side>x and lx<r and ly+side>y and ly<b:
                        stamp=displayed_crown(rendered_crown(item,side*zoom),item.get('layer_opacity',255))
                        image.alpha_composite(stamp,((lx-x)*zoom,(ly-y)*zoom))
                    continue
                with Image.open(item['file']) as stamp:
                    l0,t0=max(lx,x),max(ly,y);r0,b0=min(lx+stamp.width,r),min(ly+stamp.height,b)
                    if l0>=r0 or t0>=b0:continue
                    clip=stamp.crop((l0-lx,t0-ly,r0-lx,b0-ly)).convert('RGBA').resize(((r0-l0)*zoom,(b0-t0)*zoom),Image.Resampling.LANCZOS)
                    blend=item.get('blend_mode')
                    if blend=='overlay':
                        with Image.open(item['mask_file']) as source_mask:
                            mask=source_mask.crop((l0-lx,t0-ly,r0-lx,b0-ly)).resize(clip.size,Image.Resampling.LANCZOS)
                        overlay_crop(image,clip,mask,item['layer_opacity'],((l0-x)*zoom,(t0-y)*zoom))
                        continue
                    if blend in ('multiply','screen'):
                        dx,dy=(l0-x)*zoom,(t0-y)*zoom
                        base_crop=image.crop((dx,dy,dx+clip.width,dy+clip.height)).convert('RGB')
                        blended=(ImageChops.multiply(base_crop,clip.convert('RGB')) if blend=='multiply'
                                 else ImageChops.screen(base_crop,clip.convert('RGB')))
                        alpha=clip.getchannel('A')
                        if 'layer_opacity' in item:
                            alpha=alpha.point(lambda a: (a*item['layer_opacity']+127)//255)
                        image.paste(blended,(dx,dy),alpha)
                        continue
                    if 'layer_opacity' in item:
                        clip.putalpha(clip.getchannel('A').point(lambda a: (a*item['layer_opacity']+127)//255))
                    image.alpha_composite(clip,((l0-x)*zoom,(t0-y)*zoom))
    return image


def compose(job,cfg,geom,trees,assets,sheet,out,plan=None,workers=4,*,cad_matrix=None):
    size=job['size']; layers=[]
    def group(key,items,hidden=False):
        children=[i for i in items if i]
        if children:layers.append(dict(name=GROUP[key],children=children,hidden=hidden))
    group('paper',[rectangle('暖白纸面',0,0,*size,cfg['solid'])]); group('context',[assets.get('参照线')]);
    for k in FACE_ORDER+('zones',): group(k,geom.get(k,[]),k=='zones')
    group('surface',[assets.get(rule['name']) for rule in cfg['training']['surfaces'] if not rule.get('case_role')])
    if assets.get('lawn_base'):
        layers.append(dict(name=BASE_GROUP,children=[assets['lawn_base']],blend_mode='pass through'))
    if assets.get('lawn_overlay'):
        layers.append(dict(name=LAWN_OVERLAY,children=assets['lawn_overlay'],blend_mode='pass through'))
    if not assets.get('case_lighting'):
        group('light',assets.get('light',[]))
    case_items=[assets.get(rule['name']) for rule in cfg['training']['surfaces'] if rule.get('case_role')]
    if any(case_items):
        layers.append(dict(name='案例素材 · 原版色样',children=[item for item in case_items if item]))
    group('finish',assets.get('finish',[]))
    group('play_textures', assets.get('play_textures', []))
    hierarchy=assets.get('hierarchy',[])
    focus=[row for row in hierarchy if row['role'] in ('primary','backdrop')]
    if focus:
        layers.append(dict(name=GROUP['focus'],children=focus,blend_mode='pass through'))
    if assets.get('case_lighting'):
        group('light',assets.get('light',[]))
    if assets.get('atmosphere'):
        layers.append(dict(name=GROUP['atmosphere'],children=assets['atmosphere'],blend_mode='pass through'))
    if plan:group('ground',plan['ground'])
    shrubs=[row for row in hierarchy if row['role'].startswith('shrub_')]
    if shrubs:
        layers.append(dict(name=GROUP['shrubs'],children=shrubs,blend_mode='pass through'))
    if assets.get('bed_contours'):
        layers.append(dict(name='地被内等高线',children=[assets['bed_contours']]))
    for key,rows in assets.get('reference_details',{}).items():
        group(key,rows)
    for role in GROUND_ELEMENTS:
        group(role, geom.get(role, []))
    group('lines',[assets.get(OUTLINE_LAYER),assets.get('园路线'),assets.get('设施线')])
    group('detail_lines',[assets.get(rule['name']) for rule in cfg.get('detail_linework', [])])
    group('sign_graphics', geom.get('sign_graphics', []))
    group('track_edging', geom.get('track_edging', []))
    group('court_lines',geom.get('court_lines',[]))
    group('facility_shadows', assets.get('facility_shadows', []))
    for role in FACILITIES:
        group(role, geom.get(role, []))
    group('shade',[assets.get('树冠阴影')])
    visible_cad=trees if not plan or plan['settings']['cad_display']=='keep' else []
    tree_sets={'trees':visible_cad}
    if plan:
        for tier in reversed(TIERS):
            tree_sets[tier]=[t for t in plan['trees'] if t['tier']==tier]
    tree_layers=[]
    curves=[row for row in hierarchy if 'curve_midpoint' in row]
    for key,rows in tree_sets.items():
        items=[dict(name=' '.join(filter(None,(t['handle'],t.get('species','乔木'),t.get('planting_form'),
                    f"冠幅{t['crown_m']:g}m" if 'cad_radius_px' in t else None,
                    f"{t['graphic_role']}×{t['symbol_scale']:g}" if t.get('symbol_scale',1)!=1 else None,t['asset_id']))),file=t['stamp'],
                    **{k:t[k] for k in ('left','top','master','turn','diameter','layer_opacity','native_shadow','shadow_mode',*CROWN_OPTIONS) if k in t}) for t in rows]
        group(key,items)
        if items and curves:
            layers[-1].update(blend_mode='normal',crown_curves=curves)
        tree_layers.extend(items)
    group('branches',assets.get('branches',[]))
    group('surroundings',[row for row in assets.get('hierarchy',[]) if row['role']=='context'])
    if assets.get('branches'):
        group_for_tree={t['handle']:GROUP[key] for key,rows in tree_sets.items() for t in rows}
        names_by_handle={item['name'].split()[0]:item['name'] for item in tree_layers}
        job['branch_links']=[dict(group=group_for_tree[b['handle']],tree=names_by_handle[b['handle']],branch=b['name'])
                             for b in assets['branches']]
        job['branch_group']=GROUP['branches']
    details=[];layout=[];texts=[];ink='293F38';muted='52665C';rule='A7B09D';accent='A55D43';accent_text=accent;paper=cfg['solid']
    if cfg.get('paint'):
        paint=cfg['paint']
        ink=paint.get('ink',ink)
        muted=paint.get('muted',muted)
        accent=paint.get('accent',accent)
        accent_text=paint.get('accent_text',accent)
    def text(content,x,y,pt,font='NotoSansSC-Regular',color=ink,**kw):texts.append(dict(text=content,x=x,y=y,pt=pt,font=font,color=color,**kw))
    def bar(n,x,y,w,h,tint):layout.append(rectangle(n,x,y,w,h,tint))
    frame=cfg.get('map_frame',[132,465,4829,2792])
    header=min(1,frame[1]/465); footer=max(0,frame[3]-2792); axis_y=frame[1]-465
    bar('页眉短线',145,round(100*header),106,7,accent)
    text('LANDSCAPE PLAN',277,round(119*header),8,'NotoSansSC-Medium',muted,tracking=165)
    text(cfg['title'],139,round(320*header),41*header,'NotoSerifSC-SemiBold',ink,box=[110,round(122*header),3300,round(345*header)]);
    text(cfg['sheet_title'],4822,round(220*header),15,'NotoSerifSC-Medium',ink,align='right'); text(cfg['date']+'   /   '+cfg['sheet_code'],4822,round(310*header),8,'NotoSansSC-Medium',muted,align='right',tracking=95)
    bar('页眉界线',145,round(405*header),4674,3,ink);bar('节点区界线',145,2835+footer,4674,3,ink)
    inset_views=(cfg.get('presentation',{}).get('reference_details',{}).get('inset_views',{})
                 if any(assets.get('reference_details',{}).values()) else {})
    resolved_insets=[{**detail,**inset_views.get(detail['letter'],{})} for detail in cfg['insets']]
    def _render_inset(detail):
        a=detail['letter']; x,y,w,h=detail['dest']; cx,cy=map(round,sheet(detail['center'])); z=detail['zoom'];
        rw,rh=math.ceil(w/z),math.ceil(h/z); box=(cx-rw//2,cy-rh//2,cx-rw//2+rw,cy-rh//2+rh)
        im=composite_region(layers,box,z).crop((0,0,w,h)); file=out/('detail-'+a+'.png');im.save(file,compress_level=1)
        return detail,box,file
    if len(resolved_insets)>1:
        with ThreadPoolExecutor(max_workers=min(workers,4,len(resolved_insets))) as inset_pool:
            rendered_insets=list(inset_pool.map(_render_inset,resolved_insets))
    else:
        rendered_insets=[_render_inset(d) for d in resolved_insets]
    for detail,box,file in rendered_insets:
        a=detail['letter']; x,y,w,h=detail['dest']; z=detail['zoom']
        details.append(dict(name=a+' '+detail['title']+' · 总图取景',file=str(file),left=x,top=y))
        if curves or any('native_shadow' in tree for rows in tree_sets.values() for tree in rows):
            job.setdefault('native_insets',[]).append(dict(name=details[-1]['name'],box=box,zoom=z,dest=detail['dest'],
                file=str(file),group=GROUP['details'],layout=GROUP['layout']))
        text(a,x,y-48,11,'NotoSerifSC-SemiBold',accent_text);text(detail['title'],x+70,y-48,11,'NotoSerifSC-Medium',name='节点名称 '+a);text('1∶'+str(round(cfg['scale']/z)),x+w,y-48,7.5,'NotoSansSC-Regular',muted,align='right',name='节点比例 '+a)
        mx,my=sheet(detail['marker']);layout.extend([disc('索引 '+a+' 纸边',mx,my,25,paper),disc('索引 '+a,mx,my,20,ink)])
        text(a,mx,my+9,7.2,'NotoSansSC-Medium',paper,align='center',name='图中索引 '+a);bar('取景底线 '+a,x,y+h+3,w,2,rule)
    group('details',details)
    arrow,job['north_arrow']=board_symbol(cfg,cad_matrix)
    if arrow:
        layers.append(arrow)
    else:
        bar('CAD 坐标底板',4618,478+axis_y,198,225,paper)
        bar('CAD 坐标纵轴',4652,545+axis_y,3,88,muted);bar('CAD 坐标横轴',4652,630+axis_y,87,3,muted)
        layout.append(dict(name='坐标轴箭头',color=muted,loops=[[[4643,551+axis_y],[4653,527+axis_y],[4663,551+axis_y]],[[4734,620+axis_y],[4755,631+axis_y],[4734,641+axis_y]]]))
        text('Y',4652,516+axis_y,7.5,'NotoSansSC-Medium',muted,align='center');text('X',4770,640+axis_y,7.5,'NotoSansSC-Medium',muted);text('CAD',4650,683+axis_y,7.1,'NotoSansSC-Regular',muted,tracking=70)
    for label in [*cfg.get('labels',[]),*assets.get('road_labels',[])]:
        px,py=label['center'] if 'center' in label else sheet(label['point']); label_width=len(label['text'])*32+36
        pill_name='停车场注记底' if label['text']=='新建停车场' else label['text']+' 注记底'
        bar(pill_name,px-label_width/2,py-34,label_width,44,paper)
        text(label['text'],px,py,7.7,'NotoSansSC-Medium',muted,align='center',tracking=50)
    legend=[entry for entry in cfg['legend'] if entry.get('symbol')!='tree' or tree_layers]
    if len(legend)>9:raise ValueError('Extend the A3 legend layout for more than nine entries')
    if legend:text('图例',2085,2949+footer,11,'NotoSerifSC-Medium')
    used_colors={item['color'] for key,items in geom.items() if key!='zones' for item in items}
    used_colors.update(item['finish_target'] for items in geom.values() for item in items if 'finish_target' in item)
    three_col=len(legend)>6
    for i,entry in enumerate(legend):
        label=entry['label']
        if three_col:
            col=i%3;row=i//3; x=2088+col*430;y=3060+row*92; swatch_w=54; text_dx=74; font_pt=8.0
        else:
            col=i%2;row=i//2; x=2088+col*520;y=3060+row*92; swatch_w=68; text_dx=91; font_pt=8.5
        y+=footer
        if entry.get('symbol')=='tree':
            icon_sz=46 if three_col else 51
            with Image.open(tree_layers[0]['file']) as original:stamp=displayed_crown(original.convert('RGBA'),tree_layers[0].get('layer_opacity',255)).resize((icon_sz,icon_sz),Image.Resampling.LANCZOS)
            file=out/'legend-crown.png';stamp.save(file);layout.append(dict(name='图例 '+label,file=str(file),left=x+6,top=y-35))
        else:
            if entry['color'] not in used_colors:raise ValueError('Legend color has no corresponding visible geometry: '+label)
            label,color=lawn_legend(label,entry['color'],focus)
            bar('图例 '+label,x,y-24,swatch_w,25,color)
        text(label,x+text_dx,y,font_pt,'NotoSansSC-Regular',ink,name='图例文字 '+label)
    text('制图比例',3460,2949+footer,11,'NotoSerifSC-Medium');text('1∶'+str(cfg['scale'])+'  /  A3',3460,3065+footer,11,'NotoSansSC-Medium');
    pixels_per_m=cfg['dpi']/25.4*1000/cfg['scale']; x=3460;y=3132+footer
    step_m = next((step for step in (10, 5, 2, 1, .5, .2) if step*pixels_per_m*5 <= 1350), .1)
    seg = pixels_per_m * step_m
    scale_alt='3B4B52' if (cfg.get('paint') and cfg['paint'].get('dark')) else 'AFBAA8'
    for i in range(5):bar('图示尺 '+str(i),x+seg*i,y,seg,13,ink if i%2==0 else scale_alt)
    for i,label in [(0,'0'),(2,f'{2*step_m:g}'),(5,f'{5*step_m:g} m')]:text(label,x+i*seg,y+67,7.8,'NotoSansSC-Regular',muted,align='center')
    text(job.get('caption',cfg['context']),145,3433,7.4,'NotoSansSC-Regular',muted);text('A3   /   '+cfg['sheet_code'],4819,3433,7.7,'NotoSansSC-Medium',muted,align='right',tracking=100)
    names=[item.get('name',item['text']) for item in texts]
    repeated=[name for name,count in Counter(names).items() if count>1]
    if repeated:raise ValueError('Duplicate text layer names: '+', '.join(repeated))
    group('layout',layout); job.update(layers=layers,texts=texts,type_group=GROUP['text'],tree_group=GROUP['trees'],tree_count=len(visible_cad),review_group=GROUP['zones'] if geom.get('zones') else None)
    job['tree_groups']={GROUP[k]:len(rows) for k,rows in tree_sets.items() if rows}
    if curves and job['tree_groups']:
        job['crown_tones']=[item['name'] for item in curves]
    job['paths']=list(assets.get('bed_contour_paths',[]))
    plotted=visible_cad+(plan['trees'] if plan else [])
    for name,rows in [('CAD_tree_centers',trees),('Planting_crown_extents',[t for t in visible_cad if 'cad_radius_px' in t]),
                      ('Display_crown_extents',plotted if any(t.get('symbol_scale',1)!=1 for t in plotted) else []),
                      ('Design_tree_centers',plan['trees'] if plan else [])]:
        if rows:
            path_lines=[]
            for tree in rows:
                radius=tree.get('cad_radius_px',tree['r']) if name=='CAD_tree_centers' else tree['r']
                if name=='Display_crown_extents':
                    radius*=tree.get('symbol_scale',1)
                cx,cy=tree['center']
                path_lines.append([[cx+radius,cy],[cx,cy],[cx,cy-radius]])
            job['paths'].append(dict(name=name,lines=path_lines))
    job['expected']=dict(groups=len(layers)+1,shapes=sum('loops' in i for group in layers for i in group['children']),texts=len(texts),pixels=sum('file' in i for group in layers for i in group['children']))
    if job.get('crown_tones'):
        job['expected']['adjustments']=len(curves)*len(job['tree_groups'])
    job['edit_shape']=dict(group=GROUP['layout'],name='页眉短线',sample=[195,round(100*header)+3]); return job


def _loops_to_polygon(loops):
    shape=None
    for ring in loops:
        if len(ring)<3:continue
        poly=make_valid(Polygon(ring))
        shape=poly if shape is None else shape.symmetric_difference(poly)
    return shape


def _flatten_polygons(geom_obj):
    if geom_obj is None or geom_obj.is_empty:return []
    if geom_obj.geom_type=='Polygon':return [geom_obj]
    result=[]
    for part in getattr(geom_obj,'geoms',[]):
        result.extend(_flatten_polygons(part))
    return result


FILL_GROUPS = ('fields','parking','paving','landscape','planting','extra','activities','court_base',
               'walls','wall_tops','hardscape_paving','rocks','planter_rims',*GROUND_OBSTACLES)


def audit_fill_coverage(cfg, geom, out, *, area_threshold_m2=200.0, trees=None, lines=None):
    """Measure site and active-design-entity coverage by explicit fills and render a red-box review map."""
    px_per_m=cfg['dpi']/25.4*1000/cfg['scale']
    px2_per_m2=px_per_m**2
    site_polys=[p for item in geom.get('site',[]) for p in _flatten_polygons(_loops_to_polygon(item['loops']))]
    if not site_polys:
        return dict(site_area_m2=0.0,explicit_fill_area_m2=0.0,unfilled_area_m2=0.0,coverage_ratio=1.0,active_design_area_m2=0.0,active_design_filled_area_m2=0.0,active_design_coverage_ratio=1.0,effective_coverage_ratio=1.0,trees_outside_explicit_fill=0,trees_outside_handles=[],design_lines_outside_fill_ratio=0.0,area_threshold_m2=area_threshold_m2,unfilled_zones=[],external_unfilled_zones=[],review_image=None,status='no_site_polygon')
    site_union=unary_union(site_polys).buffer(0)
    fill_polys=[p for g in FILL_GROUPS for item in geom.get(g,[]) for p in _flatten_polygons(_loops_to_polygon(item['loops']))]
    all_fill_union=unary_union(fill_polys).buffer(0) if fill_polys else Polygon()
    fill_union=all_fill_union.intersection(site_union) if not all_fill_union.is_empty else Polygon()
    unfilled=site_union.difference(fill_union).buffer(0)
    site_m2=site_union.area/px2_per_m2
    filled_m2=fill_union.area/px2_per_m2
    unfilled_m2=unfilled.area/px2_per_m2
    coverage_ratio=filled_m2/max(1e-6,site_m2)
    trees=trees or []
    lines=lines or {}
    fill_tol=all_fill_union.buffer(0.5*px_per_m) if not all_fill_union.is_empty else Polygon()
    outside_trees=[t for t in trees if not fill_tol.contains(Point(t['center']))]
    design_line_objs=[LineString(pts) for lname in ('YYY铺装','YYY景观') for pts in lines.get(lname,[]) if len(pts)>=2]
    total_line_len=sum(ln.length for ln in design_line_objs)
    line_tol=all_fill_union.buffer(1.5*px_per_m) if not all_fill_union.is_empty else Polygon()
    outside_line_len=sum(ln.difference(line_tol).length for ln in design_line_objs) if total_line_len>0 else 0.0
    design_lines_outside_ratio=outside_line_len/max(1e-6,total_line_len) if total_line_len>0 else 0.0
    active_parts=[site_union]
    if not all_fill_union.is_empty:
        active_parts.append(all_fill_union)
    ext_signals=[Point(t['center']) for t in outside_trees]
    for item in geom.get('underlay',[]):
        up=_loops_to_polygon(item['loops'])
        if up is None or up.is_empty:continue
        if any(up.contains(pt) for pt in ext_signals) or any(up.intersects(ln) for ln in design_line_objs):
            active_parts.append(up)
    if outside_trees:
        active_parts.extend(Point(t['center']).buffer(max(t['r']*1.2,3.0*px_per_m)) for t in outside_trees)
    active_design_union=unary_union(active_parts).buffer(0)
    active_filled=all_fill_union.intersection(active_design_union) if not all_fill_union.is_empty else Polygon()
    active_unfilled=active_design_union.difference(active_filled).buffer(0)
    external_unfilled=active_unfilled.difference(site_union).buffer(0)
    active_design_m2=active_design_union.area/px2_per_m2
    active_filled_m2=active_filled.area/px2_per_m2
    active_coverage_ratio=active_filled_m2/max(1e-6,active_design_m2)
    effective_coverage_ratio=min(coverage_ratio,active_coverage_ratio)
    zones=[]
    for poly in sorted(_flatten_polygons(unfilled),key=lambda p:-p.area):
        area_m2=poly.area/px2_per_m2
        if area_m2<area_threshold_m2:continue
        rp=poly.representative_point()
        zones.append(dict(
            id=f'U{len(zones)+1}',
            area_m2=round(area_m2,1),
            bbox_sheet_px=[round(v,1) for v in poly.bounds],
            center_sheet_px=[round(rp.x,1),round(rp.y,1)],
            polygon=poly,
        ))
    ext_zones=[]
    for poly in sorted(_flatten_polygons(external_unfilled),key=lambda p:-p.area):
        area_m2=poly.area/px2_per_m2
        if area_m2<area_threshold_m2:continue
        rp=poly.representative_point()
        ext_zones.append(dict(
            id=f'E{len(ext_zones)+1}',
            area_m2=round(area_m2,1),
            bbox_sheet_px=[round(v,1) for v in poly.bounds],
            center_sheet_px=[round(rp.x,1),round(rp.y,1)],
            polygon=poly,
        ))
    # Render compact red-box visual audit image
    x0,y0,x1,y1=cfg['map_frame']
    rw,rh=1600,max(400,round(1600*(y1-y0)/max(1,x1-x0)))
    sx=rw/max(1,x1-x0); sy=rh/max(1,y1-y0)
    def to_px(pt): return (round((pt[0]-x0)*sx),round((pt[1]-y0)*sy))
    canvas=Image.new('RGB',(rw,rh),(245,246,242))
    draw=ImageDraw.Draw(canvas,'RGBA')
    def draw_poly_with_holes(poly, fill_rgba, outline_rgba):
        ext=[to_px(c) for c in poly.exterior.coords]
        if not poly.interiors:
            draw.polygon(ext,fill=fill_rgba,outline=outline_rgba)
            return
        rings=[ext]+[[to_px(c) for c in h.coords] for h in poly.interiors]
        m=color_mask(rings,(0,0,rw,rh))
        overlay=Image.new('RGBA',(rw,rh),fill_rgba)
        alpha=ImageChops.multiply(m,Image.new('L',(rw,rh),fill_rgba[3]))
        overlay.putalpha(alpha)
        canvas.paste(Image.alpha_composite(canvas.convert('RGBA'),overlay).convert('RGB'))
        for ring in rings:
            draw.line(ring+[ring[0]],fill=outline_rgba,width=1)
    for p in _flatten_polygons(site_union):
        draw_poly_with_holes(p,(218,229,198,255),(90,108,82,255))
    for p in _flatten_polygons(all_fill_union):
        draw_poly_with_holes(p,(136,166,112,255),(74,98,64,255))
    font_path=Path(r'C:\Windows\Fonts\msyh.ttc')
    font=ImageFont.truetype(str(font_path),15) if font_path.is_file() else ImageFont.load_default()
    for z in zones:
        poly=z.pop('polygon')
        draw_poly_with_holes(poly,(220,58,52,125),(190,28,28,255))
        bx0,by0,bx1,by1=z['bbox_sheet_px']
        p0=to_px((bx0,by0)); p1=to_px((bx1,by1))
        draw.rectangle((p0[0],p0[1],p1[0],p1[1]),outline=(200,20,20,255),width=2)
        cx,cy=to_px(z['center_sheet_px'])
        label=f"{z['id']}: {z['area_m2']:.0f} m2"
        draw.rectangle((cx-4,cy-4,cx+115,cy+18),fill=(255,255,255,235),outline=(190,28,28,255))
        draw.text((cx,cy-2),label,fill=(170,18,18,255),font=font)
    for z in ext_zones:
        poly=z.pop('polygon')
        draw_poly_with_holes(poly,(205,36,120,125),(170,18,90,255))
        bx0,by0,bx1,by1=z['bbox_sheet_px']
        p0=to_px((bx0,by0)); p1=to_px((bx1,by1))
        draw.rectangle((p0[0],p0[1],p1[0],p1[1]),outline=(185,18,95,255),width=2)
        cx,cy=to_px(z['center_sheet_px'])
        label=f"{z['id']}: {z['area_m2']:.0f} m2"
        draw.rectangle((cx-4,cy-4,cx+120,cy+18),fill=(255,255,255,235),outline=(170,18,90,255))
        draw.text((cx,cy-2),label,fill=(160,15,85,255),font=font)
    for t in outside_trees:
        tx,ty=to_px(t['center'])
        draw.ellipse((tx-5,ty-5,tx+5,ty+5),fill=(235,28,28,220),outline=(255,255,255,255))
    banner=f"Coverage Audit | site={coverage_ratio*100:.1f}% ({filled_m2:.0f}/{site_m2:.0f} m2) | active={active_coverage_ratio*100:.1f}% | zones={len(zones)}+{len(ext_zones)}ext | outTrees={len(outside_trees)}"
    draw.rectangle((0,0,rw,32),fill=(34,50,43,235))
    draw.text((12,6),banner,fill=(248,250,247,255),font=font)
    review_path=out/'fill-coverage-review.png'
    canvas.save(review_path)
    status='review_unfilled_zones' if (zones or ext_zones or outside_trees) else 'ok'
    report=dict(
        site_area_m2=round(site_m2,1),
        explicit_fill_area_m2=round(filled_m2,1),
        unfilled_area_m2=round(unfilled_m2,1),
        coverage_ratio=round(coverage_ratio,4),
        active_design_area_m2=round(active_design_m2,1),
        active_design_filled_area_m2=round(active_filled_m2,1),
        active_design_coverage_ratio=round(active_coverage_ratio,4),
        effective_coverage_ratio=round(effective_coverage_ratio,4),
        trees_outside_explicit_fill=len(outside_trees),
        trees_outside_handles=[t['handle'] for t in outside_trees[:30]],
        design_lines_outside_fill_ratio=round(design_lines_outside_ratio,4),
        area_threshold_m2=area_threshold_m2,
        unfilled_zones=zones,
        external_unfilled_zones=ext_zones,
        review_image=str(review_path),
        status=status,
    )
    (out/'fill-coverage-audit.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return report


def project_coverage(cfg, geom, out, threshold, trees, lines, cache_dir):
    def audit():
        return audit_fill_coverage(cfg, geom, out, area_threshold_m2=threshold, trees=trees, lines=lines)

    if cache_dir is None:
        return audit(), False
    inputs = [sha(Path(__file__)), cfg['dpi'], cfg['scale'], cfg['map_frame'], threshold,
              [[item['loops'] for item in geom.get(group, [])] for group in ('site','underlay',*FILL_GROUPS)],
              [(tree['handle'],tree['center'],tree['r']) for tree in trees],
              [lines.get(layer, []) for layer in ('YYY铺装','YYY景观')]]
    key = hashlib.sha256(json.dumps(inputs, separators=(',', ':')).encode()).hexdigest()
    entry = cache_dir / f'coverage-{key}.json'
    review = out / 'fill-coverage-review.png'

    def load():
        record = read(entry)
        coverage = record['coverage']
        if record['png'] is not None:
            review.write_bytes(base64.b64decode(record['png'], validate=True))
            coverage['review_image'] = str(review)
        return coverage

    def build():
        coverage = audit()
        png = base64.b64encode(review.read_bytes()).decode('ascii') if coverage['review_image'] else None
        atomic_json_write(entry, {'coverage': dict(coverage, review_image=None), 'png': png})
        return coverage

    coverage, hit = cached_result(entry, load, build)
    write(out/'fill-coverage-audit.json', coverage)
    return coverage, hit


def default_site_recipe(cfg):
    """Select a collection preset for a brief with no existing style selection."""
    training = cfg.get('training') or {}
    if any(cfg.get(key) for key in ('style', 'style_recipe', 'style_id')) or any(
        training.get(key) for key in ('profile', 'asset_case', 'custom_surface_palette', 'custom_shadow')
    ):
        return None
    fields = ('site_type', 'terrain_type', 'project_type', 'terrain', 'site_domain', 'title')
    text = ' '.join(cfg[key] for key in fields if isinstance(cfg.get(key), str)).lower()
    presets = Path(__file__).resolve().parents[1] / 'assets' / 'plan-collection' / 'presets'
    if any(term in text for term in ('小区', '居住区', '住宅区', '住区', 'residential')):
        return presets / 'residential.json'
    if any(term in text for term in ('山地', '山坡', '山林地形', 'hillside', 'mountain')):
        return presets / 'hills.json'
    return None


def main():
    configure_utf8_stdio()
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('source_job',type=Path);parser.add_argument('dxf',type=Path);parser.add_argument('brief',type=Path);parser.add_argument('work',type=Path);parser.add_argument('delivery',type=Path)
    parser.add_argument('--workers',type=int,default=4,help='Parallel worker count (1-16)');parser.add_argument('--benchmark',action='store_true')
    parser.add_argument('--lock-timeout',type=int,default=300,help='Maximum seconds to wait for the native Photoshop brush writer')
    parser.add_argument('--speed-profile',choices=('fast','balanced','strict'),default='strict',help='Rendering and Photoshop proof tier')
    parser.add_argument('--preflight-coverage',action='store_true',help='Run CAD geometry load, asset guardrails and fill-coverage audit only, then exit before staging')
    parser.add_argument('--min-coverage-ratio',type=float,default=0.0,help='Fail if explicit site fill coverage falls below this fraction (0..1)')
    parser.add_argument('--coverage-threshold-m2',type=float,default=200.0,help='Minimum area in m2 to flag a contiguous site-base-only unfilled zone')
    parser.add_argument('--style-recipe',type=Path,default=None,help='Optional JSON recipe produced by select_landscape_style.py --recipe-out')
    parser.add_argument('--style',help='Catalogued style ID, full name, or style description')
    parser.add_argument('--track-style',default='',help='Greenway/jogging track color override (auto, blue_track, purple_track, red_track, gray_track, dual_lane_track, off, or JSON)')
    parser.add_argument('--court-palettes',default='',help='Sports court fixed palette override (auto, off, sport=preset comma list, or JSON)')
    parser.add_argument('--cad-cache',type=Path,help='Share a fingerprinted geometry cache when changing styles')
    parser.add_argument('--planting-design',type=Path,help='Planting proposal options, overriding brief.planting_design')
    parser.add_argument('--icc',type=Path,default=Path(os.environ.get('WINDIR','C:/Windows'))/'System32/spool/drivers/color/sRGB Color Space Profile.icm');args=parser.parse_args()
    args.workers=max(1,min(16,int(args.workers)))
    start=time.perf_counter(); cfg=read(args.brief); src=read(args.source_job); out=args.work.resolve(); delivery=args.delivery.resolve();stem=cfg['title']+'-景观彩平-A3'
    if 'north_arrow' in src:
        cfg.setdefault('north_arrow',src['north_arrow'])
    base_cfg=cfg
    if args.track_style or args.court_palettes:
        cfg=deepcopy(cfg)
        pres=cfg.setdefault('presentation',{})
        if args.track_style:
            raw_ts=args.track_style.strip()
            pres['track_style']=json.loads(raw_ts) if raw_ts.startswith('{') else raw_ts
        if args.court_palettes:
            raw_cp=args.court_palettes.strip()
            if raw_cp.startswith('{'):
                pres['court_palettes']=json.loads(raw_cp)
            elif '=' in raw_cp:
                pres['court_palettes']={k.strip():v.strip() for part in raw_cp.split(',') if '=' in part for k,v in [part.split('=',1)]}
            else:
                pres['court_palettes']=raw_cp
    applied_recipe=None
    if args.style and args.style_recipe:
        parser.error('select either --style or --style-recipe')
    if not args.style and not args.style_recipe:
        args.style_recipe = default_site_recipe(cfg)
    if args.style or args.style_recipe:
        cfg,applied_recipe=apply_style_recipe(cfg,args.style_recipe or named_recipe(args.brief,args.style))
    elif cfg.get('presentation'):
        cfg=deepcopy(cfg)
        paint_settings(cfg,{})
    elif cfg.get('court_occurrences') or any(r.get('palette_role') in ('track','court') for r in cfg.get('training',{}).get('surfaces',[])):
        cfg=deepcopy(cfg)
        paint_settings(cfg,{})
    if not args.preflight_coverage and ((out/'print-job.json').exists() or (delivery/(stem+'.psd')).exists()):raise FileExistsError('Choose fresh work and delivery locations')
    if src['units']!='m' or sha(args.dxf)!=src['source_dxf_sha256'] or cfg['dwg_sha256']!=src['source_dwg_sha256']:raise ValueError('Source identity or units changed')
    if src['cad_to_pixel']!=[[cfg['source_px_per_m'],0,cfg['source_origin_px'][0]],[0,-cfg['source_px_per_m'],cfg['source_origin_px'][1]]]:raise ValueError('Reviewed source transform changed')
    if cfg['sheet_mm'] != [420,297] or cfg['dpi']!=300:raise ValueError('This board layout is designed for A3 landscape at 300 ppi; adapt layout before using a different paper size')
    if not args.icc.is_file():raise FileNotFoundError(args.icc)
    out.mkdir(parents=True,exist_ok=True);delivery.mkdir(parents=True,exist_ok=True)
    options=read(args.planting_design) if args.planting_design else cfg.get('planting_design')
    if options is None and not applied_recipe and not cfg['training'].get('asset_case') and cfg.get('reference_planting'):
        options=read(args.brief.parent/cfg['reference_planting'])
    settings=project_settings(options,cfg,args.brief,applied_recipe) if options is not None else None
    scene,cache_hit=registered_scene(base_cfg,src,args)
    geom,trees,lines,controls,ledger,sheet,courts,details,detail_specs=scene
    ppm=cfg['dpi']/25.4*1000/cfg['scale']
    planting_spec=cfg.get('canopy_design',src.get('canopy_design',{}))
    if isinstance(planting_spec,str):
        planting_spec=read(args.brief.parent/planting_spec)
    if planting_spec.get('source_dwg_sha256',src['source_dwg_sha256'])!=src['source_dwg_sha256']:
        raise ValueError('Planting zones belong to a different project drawing')
    visible_stems=trees if not settings or settings['cad_display']=='keep' else []
    if visible_stems:
        source_by_handle={row['handle']:row for row in src['trees']}
        for tree in visible_stems:
            source_tree=source_by_handle[tree['handle']]
            tree.update({key:source_tree[key] for key in ('species','measured_crown_m','measurement_source') if key in source_tree})
        if settings and settings.get('retained_mix') and not planting_spec:
            assign_retained_species(settings,geom['fields'],trees,details['planters'],ppm)
        prepare_stems(visible_stems,geom,details,planting_spec,settings,ppm)
        if settings:
            settings['cad_species'].update({tree['handle']:tree['species'] for tree in visible_stems})
            for tree in visible_stems:
                settings['species'].setdefault(tree['species'],dict(tier='high' if tree['height_m']>=10 else 'mid',weight=0))
    bind_stone_finishes(cfg, details)
    configure_hierarchy(cfg,geom)
    brush_surfaces=bind_board_case(cfg,settings,applied_recipe)
    if 'stone_paving' in cfg:
        from stone_materials import bind_paving
        bind_paving(cfg)
    selected_case=(cfg['training'].get('asset_selection') or {})
    source_case_bound=bool(selected_case.get('sheet') and selected_case.get('source_sha256'))
    case_lighting = source_case_bound and bool(cfg.get('paint'))
    if cfg.get('presentation'):
        cfg['presentation']['named_style']=bool(applied_recipe)
        spec_surface={} if source_case_bound else cfg['presentation'].get('specimen_surface_style') or {}
        allow_photo_lawn=spec_surface.get('use_photo_lawn',True)
        cfg['presentation']['use_lawn_overlay']=bool(brush_surfaces and cfg['presentation'].get('lawn_overlay') and allow_photo_lawn)
    preset_crowns = source_case_bound or selected_case.get('case') == 'native'
    style_ids = set(palette_crowns(settings) if settings else selected_case.get('accent_crowns', []))
    if preset_crowns or selected_case.get('id') == 'psd/1174578184':
        style_ids.update(selected_case['allowed'])
    add_pool_sample(cfg, geom, selected_case)
    library=resolve_library(args.brief,cfg,style_ids)
    finish=configure_finish(cfg,library) if not brush_surfaces else None
    case_lighting=bool(case_lighting or finish)
    color_geometry(cfg,geom,detail_specs)
    activity_names = {item['name'] for item in geom.get('activities', [])}
    for row in ledger:
        if row['name'] in activity_names:
            row['group'] = 'activities'
    if geom.get('road_context'):
        paint=cfg.get('paint',{})
        if paint.get('palette_active') and paint.get('colors',{}).get('parking'):
            geom['road_context'][0]['color']=mix(paint['colors']['parking'],cfg['solid'],.38)
        for item in geom.get('road_survey',[]):
            item['color']=linework_color(cfg)
    cad_seconds=time.perf_counter()-start;frame=cfg['map_frame'];size=[round(v/25.4*cfg['dpi']) for v in cfg['sheet_mm']]
    write(out/'site-details.json', details)
    coverage_cache = args.cad_cache if args.speed_profile != 'strict' and not args.preflight_coverage else None
    coverage_audit, coverage_hit = project_coverage(cfg, geom, out, args.coverage_threshold_m2,
                                                   trees, lines, coverage_cache)
    if args.min_coverage_ratio>0 and coverage_audit['effective_coverage_ratio']<args.min_coverage_ratio:
        raise ValueError(f"Explicit fill coverage site={coverage_audit['coverage_ratio']:.3f}, active={coverage_audit['active_design_coverage_ratio']:.3f} is below required {args.min_coverage_ratio:.3f}; out_trees={coverage_audit['trees_outside_explicit_fill']}; inspect {coverage_audit['review_image']}")
    plan=None
    layout_start=time.perf_counter()
    if settings is not None:
        plan=design_planting(geom,trees,frame,cfg['dpi']/25.4*1000/cfg['scale'],settings)
    layout_seconds=time.perf_counter()-layout_start
    if args.preflight_coverage:
        print(json.dumps({'preflight_coverage':coverage_audit,'guardrails':library.get('guardrail_checks'),'applied_style_recipe':applied_recipe},ensure_ascii=False,indent=2))
        return
    visible=visible_crowns(plan,trees) if plan else trees
    if plan:
        describe_proposals(plan,planting_spec,ppm)
    scale_feature_trees(visible,planting_spec,settings,geom,frame,ppm)
    if plan and (cfg['training'].get('asset_selection') or {}).get('format')=='reference_psd':
        accents=cfg['training']['focal_crowns']
        bound_species=settings['seasonal_bindings'].get(settings['season'],{})
        for tree in trees:
            if tree.get('species') not in bound_species and tree['handle'] in cfg['training']['focal_tree_handles'] and accents:
                tree['style_asset_id']=accents[int(tree['handle'],16)%len(accents)]
    if selected_case.get('id')=='psd/1174578184':
        species=selected_case['species_symbols']
        bindings=settings['seasonal_bindings'].get(settings['season'],{}) if settings else {}
        for tree in visible:
            name=tree.get('species')
            if name in bindings:
                tree['style_asset_id']=bindings[name]
            elif name in species and species[name]=='PARK-NEEDLE':
                tree['style_asset_id']='PARK-NEEDLE'
            elif tree.get('is_focal_tree') or tree.get('graphic_role') in ('主景','主景树') or tree['handle'] in cfg['training']['focal_tree_handles']:
                tree['style_asset_id']='PARK-FOCAL'
            elif name in species:
                tree['style_asset_id']=species[name]
    if preset_crowns and visible:
        bindings=settings['seasonal_bindings'].get(settings['season'],{}) if settings else {}
        bind_species_symbols(visible,selected_case,library,cfg['training']['large_at_px'],bindings)
    if plan:write(out/'planting-plan.json',plan)
    domains=effect_domains(cfg,geom)
    center=focus_point(cfg,domains)
    support_group=cfg.get('presentation',{}).get('focus',{}).get('secondary_group')
    if support_group and geom.get(support_group):
        centroid=unary_union([_loops_to_polygon(o['loops']) for o in geom[support_group]]).centroid
        cfg['presentation']['secondary_center']=[centroid.x,centroid.y]
    ppm=cfg['dpi']/25.4*1000/cfg['scale']
    specs=bind_crowns(visible,cfg,library,out);perf=dict(workers=args.workers,canopy_assets=len(specs),cad_and_sources_seconds=cad_seconds,cad_cache_hit=cache_hit)
    perf['coverage_cache_hit'] = coverage_hit
    generic_shadow_trees = [tree for tree in visible if tree['shadow_mode'] == 'generic']
    angles = {t['native_shadow']['angle'] for t in visible if t.get('native_shadow', {}).get('useGlobalLight')}
    if len(angles) > 1:
        raise ValueError('Conflicting source PSD global angles in one tree preset')
    presentation=cfg.get('presentation') or {}
    radius=presentation.get('focus',{}).get('radius_m',58)*ppm
    global_light=resolve_global_light(cfg, visible)
    if center:
        for tree in visible:
            tree['shadow_strength']=round(.92+.10*focus_weight(*tree['center'],center,radius),3)
    if plan:perf['planting_layout_seconds']=layout_seconds
    surface_tasks=material_tasks(cfg,geom,library,out,domains=domains)
    def material_pixel_hash(item):
        with Image.open(item['file']) as im:return hashlib.sha256(im.tobytes()).hexdigest()
    if args.benchmark:
        t0=time.perf_counter();baseline={name:digest for name,digest,_ in map(crown_worker,specs)}
        serial_materials={key:material_pixel_hash(material_worker(task)) for key,task in surface_tasks.items()};perf['serial_asset_seconds']=time.perf_counter()-t0
    t0=time.perf_counter();assets={};jobs={};pids=set()
    executor_cls = ProcessPoolExecutor if args.benchmark else ThreadPoolExecutor
    outline_geom = dict(geom,ground=plan['ground']) if plan else geom
    outline_color = '#'+linework_color(cfg)
    outline_width = .14*cfg['dpi']/25.4
    def _outline_worker():
        edges=visible_face_edges(outline_geom,frame)
        return lines_asset((OUTLINE_LAYER,[(outline_color,outline_width,edges)],frame,out/'cad-outlines.png'))
    branch_tasks = {}
    branch_records = []
    for tree in visible:
        branch_id=library['crowns'][tree['asset_id']].get('branch_id')
        if branch_id:
            meta=library['branch_art'][branch_id]
            stamp=out/f"{branch_id}-{tree['diameter']}-{tree['turn']}.png"
            branch_tasks.setdefault(str(stamp),(meta['file'],tree['diameter'],tree['turn'],stamp))
            branch_records.append(dict(name=tree['handle']+' 树-白',left=tree['left'],top=tree['top'],file=str(stamp),
                layer_opacity=meta['layer_opacity'],branch_id=branch_id,handle=tree['handle']))
    def _branch_worker(item):
        from trained_plan_assets import crown_image
        src_file,diam,turn,stamp=item
        if not stamp.is_file():
            crown_image(src_file,diam,turn).save(stamp,compress_level=1)
        return str(stamp)
    measured_contours = None
    if cfg.get('ground_terrain'):
        terrain_raw = read(args.brief.parent / cfg['ground_terrain'])
        x_origin, y_origin = sheet([axis[2] for axis in src['cad_to_pixel']])
        measured_contours = [
            (float(c['z_m']), [[ppm * x + x_origin, -ppm * y + y_origin] for x, y in c['xy']])
            for c in terrain_raw.get('contours', ())
            if len(c.get('xy', ())) >= 2
        ]
    contour_paths=[p for _,_,paths in detail_specs.get(presentation.get('contour'),[]) for p in paths]
    use_global_lawn_lighting = bool(
        cfg.get('paint') and domains['lawn'][0] and not presentation.get('use_lawn_overlay')
        and (case_lighting or applied_recipe or cfg.get('global_light')
             or presentation.get('global_light') or cfg['training'].get('original_case_turf'))
    )
    with executor_cls(max_workers=args.workers) as pool:
        brush_job=None
        global_lawn_job=None
        finish_job=pool.submit(build_finishes,cfg,domains,out) if finish else None
        focus_job=(pool.submit(hierarchy_layers,cfg,outline_geom,domains,center,radius,out,bool(visible)) if cfg.get('visual_hierarchy') else None)
        details_job=(pool.submit(build_details,cfg,geom,visible,domains,details,detail_specs,library,args.brief,out)
                     if brush_surfaces and not applied_recipe and presentation.get('reference_details') else None)
        overlay_job=(pool.submit(prepare_lawn_layers,cfg,domains,center,radius,args.brief,out)
                     if presentation.get('use_lawn_overlay') else None)
        spec_surface={} if source_case_bound else dict(presentation.get('specimen_surface_style') or {})
        if not source_case_bound and cfg.get('paint',{}).get('dark') and not spec_surface.get('atmosphere'):
            spec_surface.update(atmosphere='night_lighting', atmosphere_opacity=0.72)
        skip_charcoal_brushes=(spec_surface.get('atmosphere') in ('flat_clean','night_lighting'))
        if presentation and cfg.get('paint') and not skip_charcoal_brushes and (not source_case_bound or case_lighting):
            brush_job=pool.submit(print_brushes,cfg,domains,contour_paths,center,radius,out,
                                  (args.cad_cache or out)/'native-brush',args.icc,
                                  presentation.get('reference_texture',{}).get('water_grain_width_m')
                                  if brush_surfaces and not applied_recipe else None,
                                  global_light=global_light,skip_lawn=use_global_lawn_lighting,lock_timeout=args.lock_timeout)
        if use_global_lawn_lighting:
            global_lawn_job=pool.submit(build_global_lawn_lighting,cfg,geom,domains,visible,contour_paths,
                                        library,out,global_light,measured_contours=measured_contours)
        atmosphere_job=(pool.submit(build_style_atmosphere,spec_surface,frame,geom,visible,center,radius,out)
                        if spec_surface.get('atmosphere') else None)
        crown_futs=[pool.submit(crown_worker,spec) for spec in specs]
        materials={key:pool.submit(material_worker,task) for key,task in surface_tasks.items()}
        for name,layernames in [('参照线',('HYD','TER')),('园路线',('YYY铺装',)),('设施线',('YYY景观','YYY小品','YYY护栏'))]:
            specs2=[(*cfg['line_styles'][key],lines[key]) for key in layernames if key in lines]; jobs[name]=pool.submit(lines_asset,(name,specs2,frame,out/(name+'.png')))
        for i, (name, line_specs) in enumerate(detail_specs.items()):
            jobs[name]=pool.submit(lines_asset,(name,line_specs,frame,out/f'cad-detail-{i}.png'))
        if args.benchmark:
            edges=visible_face_edges(outline_geom,frame)
            jobs[OUTLINE_LAYER]=pool.submit(lines_asset,(OUTLINE_LAYER,[(outline_color,outline_width,edges)],frame,out/'cad-outlines.png'))
        else:
            jobs[OUTLINE_LAYER]=pool.submit(_outline_worker)
        branch_futs=[pool.submit(_branch_worker,task) for task in branch_tasks.values()] if (branch_tasks and not args.benchmark) else []
        for fut in crown_futs:
            name,digest,pid=fut.result()
            if args.benchmark and digest!=baseline[name]:raise ValueError('Parallel source crown changed '+name)
            pids.add(pid)
        if generic_shadow_trees:
            jobs['树冠阴影'] = pool.submit(
                crown_shadows, generic_shadow_trees, frame, out/'树冠阴影.png',
                cfg['training'].get('shadow_preset'), global_light
            )
        for key,result in materials.items():
            item=result.result();assets[key]=item
            if args.benchmark and material_pixel_hash(item)!=serial_materials[key]:raise ValueError('Parallel material changed '+key)
        perf['parallel_asset_seconds']=time.perf_counter()-t0;perf['worker_processes_used_for_crowns']=len(pids);perf['source_tree_variants']=len(specs);perf['material_plates']=len(materials)
        if args.benchmark:perf.update(asset_speedup=perf['serial_asset_seconds']/perf['parallel_asset_seconds'],identical_asset_outputs=len(baseline)+len(materials))
        for name,future in jobs.items():assets[name]=future.result()
        assets['light'],brush_record=brush_job.result() if brush_job else ([],{})
        assets['finish']=finish_job.result() if finish_job else []
        assets['hierarchy'],hierarchy=focus_job.result() if focus_job else ([],{})
        global_lawn_layers,global_lawn_summary=global_lawn_job.result() if global_lawn_job else ([],{})
        if global_lawn_layers:
            assets['light']=list(assets['light'])+list(global_lawn_layers)
        if atmosphere_job:
            if spec_surface.get('atmosphere') == 'night_lighting':
                assets['atmosphere']=atmosphere_job.result()
            else:
                assets['light']=list(assets['light'])+list(atmosphere_job.result())
        assets['lawn_base'],assets['lawn_overlay']=overlay_job.result() if overlay_job else (None,[])
        assets['reference_details'],detail_sources=details_job.result() if details_job else ({},{})
        for fut in branch_futs:
            fut.result()
    if branch_tasks and args.benchmark:
        for task in branch_tasks.values():
            _branch_worker(task)
    assets['branches']=branch_records
    assets['play_textures'] = play_texture_layers(geom, ppm, out)
    assets['case_lighting'] = case_lighting
    assets['facility_shadows'] = prepare_facilities(cfg, geom, details, visible, _loops_to_polygon,
                                                    global_light=global_light)
    if assets['facility_shadows']:
        write(out/'site-details.json', details)
    line_opacity={'参照线':95,OUTLINE_LAYER:212,'园路线':205,presentation.get('contour'):132}
    line_opacity.update({d['name']:158 for d in cfg.get('detail_linework',[]) if d.get('hatch_pattern')})
    if details_job:
        line_opacity.update(presentation['reference_details'].get('white_line_opacity',{}))
    for name, opacity in line_opacity.items():
        if assets.get(name):
            assets[name]['layer_opacity']=opacity
    is_strict = (args.speed_profile == 'strict')
    job=dict(size=size,dpi=cfg['dpi'],profile='sRGB IEC61966-2.1',icc=str(args.icc.resolve()),stage=str(out/'stage.psd'),output=str(delivery/(stem+'.psd')),preview=str(delivery/(stem+'.png')),document_title=cfg['title']+' · 景观总平面图',caption=cfg['context'],speed_profile=args.speed_profile,reopen_in_ps=(args.speed_profile!='fast'),run_edit_probe=is_strict)
    job['stage_workers'] = args.workers
    if is_strict:
        job['before']=str(out/'before.png')
    if details_job:
        job['caption']=presentation['reference_details'].get('caption',job['caption'])
    if plan:
        counts=plan['tier_counts']
        job['caption']=(f"{settings['style_palette']['name']} · {SEASON_NAMES[settings['season']]}季配植　"
                        f"高层 {counts['high']} 株　中层 {counts['mid']} 株　低层 {counts['low']} 株　"
                        f"方案地被 {plan['ground_area_m2']:.0f} m²　另显示 CAD 原树 {plan['visible_cad_count']} 株")
        if settings.get('retained_mix'):
            grade_basis = '项目苗木表' if settings.get('stock_basis') == 'project' else '参考苗木规格'
            job['caption']=(f"夏季配植　原位配置 {plan['visible_cad_count']} 株　增植 {len(plan['trees'])} 株　"
                            f"地被 {plan['ground_area_m2']:.0f} m²　树种为方案建议，新增冠幅采用{grade_basis}。")
        if any(t.get('symbol_scale',1) != 1 for t in visible):
            job['caption'] += '　树圈经图面缩放，冠幅见规格。'
    if cfg.get('ground_terrain'):
        from ground_relations import contours_on_print_sheet
        terrain_file=args.brief.parent/cfg['ground_terrain']
        x_origin,y_origin=sheet([axis[2] for axis in src['cad_to_pixel']])
        metric_transform=[[ppm,0,x_origin],[0,-ppm,y_origin]]
        beds=plan['ground'] if plan else geom.get('planting',[])
        ink,paths,rows=contours_on_print_sheet(read(terrain_file),src['source_dwg_sha256'],beds,
                                              metric_transform,size,out/'bed-contours.png',linework_color(cfg))
        assets.update(bed_contours=ink,bed_contour_paths=paths)
        write(out/'ground-contours.json',dict(source_sha256=sha(terrain_file),contours=rows))
    if visible_stems and not plan:
        season_name=SEASON_NAMES[visible_stems[0]['foliage_season']]
        job['caption']=f"{season_name}季配植方案 · CAD 原位 {len(visible_stems)} 株 · 主景与孤植树圈按图面放大，实尺冠幅与图示倍率见配植表。"
    if details.get('road_context'):
        assets['road_labels']=details['road_context']['labels']
        job['caption']+='　周边道路按规划红线表示，非现状车道。'
    transform=src['cad_to_pixel'];f=cfg['dpi']/25.4*1000/cfg['scale']/transform[0][0];ox,oy=cfg['map_offset'];matrix=[[transform[0][0]*f,0,transform[0][2]*f+ox],[0,transform[1][1]*f,transform[1][2]*f+oy]]
    compose(job,cfg,geom,trees,assets,sheet,out,plan,workers=args.workers,cad_matrix=matrix)
    job['paths'].extend(details.get('road_context',{}).get('paths',[]))
    job['crown_shadow_handles'] = [tree['handle'] for tree in generic_shadow_trees]
    if angles:
        job['crown_global_angle'] = next(iter(angles))
    if is_strict:
        if job.get('crown_tones'):
            job['crown_tone_proof']=dict(file=str(out/'crown-tones-off.png'),frame=frame)
        for key in ('focus','shrubs','surroundings'):
            if any(row['name']==GROUP[key] for row in job['layers']):
                job[key+'_proof']=dict(group=GROUP[key],file=str(out/(key+'-off.png')),frame=frame)
        if assets['finish']:
            job['finish_proof']=dict(group=GROUP['finish'],file=str(out/'surface-finish-off.png'),frame=frame)
        if assets.get('树冠阴影'):
            job['crown_shadow_proof'] = dict(group=GROUP['shade'], file=str(out/'crown-shadow-off.png'))
        effect_handles = [t['handle'] for t in visible if t.get('native_shadow', {}).get('opacity', 0) > 0]
        if effect_handles:
            job['native_shadow_proof'] = dict(file=str(out/'native-shadow-off.png'), handles=effect_handles)
        proof_targets=[GROUP['context'],GROUP['lines'],GROUP['detail_lines'],GROUP['court_lines']]
        if geom.get('track_edging') and all(i.get('color','').upper()==linework_color(cfg) for i in geom['track_edging']):
            proof_targets.append(GROUP['track_edging'])
        line_groups=[g['name'] for g in job['layers'] if g['name'] in proof_targets]
        if line_groups:
            job['linework_proof']=dict(groups=line_groups,color=linework_color(cfg),frame=frame,file=str(out/'linework-off.png'))
        if (brush_surfaces or case_lighting or use_global_lawn_lighting) and assets['light']:
            job['light_proof']=dict(group=GROUP['light'],file=str(out/'light-off.png'),frame=frame)
        if assets.get('lawn_overlay'):
            job['overlay_proof']=dict(group=LAWN_OVERLAY,file=str(out/'overlay-off.png'),frame=frame)
        if assets.get('lawn_base'):
            job['lawn_base_proof']=dict(group=BASE_GROUP,file=str(out/'lawn-base-off.png'),frame=frame)
        if any(assets['reference_details'].values()):
            job['reference_detail_proof']=dict(groups=[GROUP[k] for k,v in assets['reference_details'].items() if v],
                                               file=str(out/'reference-detail-off.png'),frame=frame)
        job['proof_png_compression'] = proof_compression(job, out)
    job['paths'].extend(dict(name='Court_'+court['insert'],lines=[p['points'] for p in court['paths']]) for court in courts)
    write(out/'print-job.json',job)
    # Only the native finishing instructions cross the Photoshop scripting bridge.
    native={key:value for key,value in job.items() if key not in ('layers','paths','crown_shadow_handles')}
    native['paths']=[dict(name=p['name'],count=len(p['lines'])) for p in job['paths']]
    native['staged_layer_count']=True
    write(out/'native-job.json',native)
    perf['total_prepare_seconds_including_benchmark']=time.perf_counter()-start
    reg=dict(source_dwg_sha256=cfg['dwg_sha256'],source_dxf_sha256=src['source_dxf_sha256'],
             registered_job_sha256=sha(args.source_job),brief_sha256=sha(args.brief),
             cad_to_sheet=matrix,source_to_sheet=[f,ox,oy],geometry=ledger,controls=controls,trees=trees,courts=courts,group_names=GROUP,performance=perf,library=library,coverage_audit=coverage_audit,applied_style_recipe=applied_recipe,north_arrow=job['north_arrow'])
    if visible_stems:
        schedule=delivery/(cfg['title']+'-原位乔木配植表.csv')
        write_stem_schedule(schedule,visible_stems,matrix)
        reg['stem_design']=dict(schedule=str(schedule),schedule_sha256=sha(schedule),
                                stock_review=planting_spec.get('stock_review','按已绑定项目表或技能库建议规格配植'))
    if plan:
        reg['planting_design']=dict(plan_sha256=sha(out/'planting-plan.json'),trees=plan['trees'],frame=frame)
    reg['site_details'] = details
    if activity_names:
        reg['play_surfaces'] = [dict(handle=face['name'].split()[0], surface=face['play_surface'],
            source_layer=face.get('source_layer'), label=face.get('play_label'), color=face['color'],
            locked='locked_color' in face) for face in geom['activities'] if face.get('play_surface')]
    if detail_sources:
        reg['detail_sources'] = detail_sources
    if details_job:
        reg['reference_details']=presentation['reference_details']
    if assets['finish']:
        reg['surface_finish']=dict(finish,domains=[item['domain'] for item in assets['finish']])
    if assets['hierarchy']:
        reg['visual_hierarchy']=hierarchy
    if (presentation or global_lawn_summary or finish) and (assets['light'] or assets.get('atmosphere') or assets['lawn_base'] or assets['finish'] or assets['hierarchy']):
        reg['presentation']=dict(medium=cfg.get('paint',{}).get('medium',presentation.get('medium')),focus=center,radius_m=radius/ppm,native_brush=brush_record,
            case_lighting=case_lighting,
            original_case_turf=cfg['training'].get('original_case_turf', False),
            global_light=global_light,
            contour=presentation.get('contour'),domain_objects={
                domain:[[item['name'] for item in array] for array in pair] for domain,pair in domains.items()})
        if global_lawn_summary:
            reg['presentation']['global_lawn_lighting']=global_lawn_summary
        if assets['lawn_base']:
            reg['presentation']['lawn_exclusions']=presentation['lawn_overlay'].get('exclude_fields', [])
    ref = presentation.get('reference_texture', {})
    if not applied_recipe and ref.get('comparison'):
        reg.setdefault('presentation',{})['reference_review'] = dict(samples=ref['comparison'], scale=ref['scale'])
    if cfg.get('paint'):
        paint_meta=cfg['paint']
        paint_summary=dict(
            medium=paint_meta.get('medium'),
            base_palette=paint_meta.get('base_palette'),
            ink=paint_meta.get('ink'),
            muted=paint_meta.get('muted'),
            accent=paint_meta.get('accent'),
            accent_text=paint_meta.get('accent_text'),
            locked_roles=paint_meta.get('locked_roles'),
            aesthetic_strategy=paint_meta.get('aesthetic_strategy'),
        )
        if paint_meta.get('activity_palettes'):
            paint_summary['activity_palettes'] = paint_meta['activity_palettes']
        if paint_meta.get('track_style'):
            ts=paint_meta['track_style']
            paint_summary['track_style']=dict(
                family=ts.get('family'),
                variant=ts.get('variant'),
                surface_hex=ts.get('surface_hex'),
                secondary_hex=ts.get('secondary_hex'),
                white_edging_required=bool((ts.get('white_edging') or {}).get('required', True)),
                white_edging_width_m=(ts.get('white_edging') or {}).get('resolved_plan_width_m'),
                auto_selected=bool(ts.get('auto_selected', False)),
                edging_ring_count=sum(len(item.get('loops') or []) for item in geom.get('track_edging', [])),
            )
        if paint_meta.get('court_palettes'):
            paint_summary['court_palettes']={
                sport: dict(
                    preset=info.get('preset'),
                    inner_court=info.get('inner_court'),
                    outer_apron=info.get('outer_apron'),
                    accent_zone=info.get('accent_zone'),
                    line_color=info.get('line_color'),
                )
                for sport, info in paint_meta['court_palettes'].items()
            }
        reg.setdefault('presentation',{})['paint_summary']=paint_summary
    write(out/'registration.json',reg);print(json.dumps({'size':size,'groups':len(job['layers'])+1,'expected':job['expected'],'performance':perf},ensure_ascii=False))


if __name__=='__main__':main()

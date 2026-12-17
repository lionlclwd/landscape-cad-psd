"""Audit a Photoshop-saved board against the raw DXF, native paths and exported proofs."""
import argparse
import hashlib
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

import ezdxf
import numpy as np
import shapely
from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat
from psd_tools import PSDImage
from psd_tools.constants import Resource, Tag
from psd_tools.psd.vector import Path as NativePath
from shapely import make_valid
from shapely.geometry import GeometryCollection, Polygon
from _io_utils import configure_utf8_stdio
from hardscape import footprint
from site_details import facility_shadow_shape, ring_points
from ezdxf.render.hatching import hatch_entity
from trained_plan_assets import crown_image, rendered_crown, texture_window
from crown_sources import bind_source_effect, native_shadow, read_source_layers
from site_light import mask_for
from board_style import lawn_faces
from lawn_overlay import lawn_tile
from native_brush import water_grain_field
from reference_materials import compare_materials
from reference_details import BED_OBSTACLES, figure_cutouts, figure_stamp, walk_barriers
from planting_design import TIERS, apportion, board_geometry, eligible_beds, polygons, ring_shape, shape_loops, tree_symbol_scale
from planting_stock import canopy_checks, stock_lots
from style_asset_cases import INDEX, RULES, SKILL, covered_tree_choices, ground_palette, load as load_case_index, select_case
from turtleback import flatten_knots
from aesthetic_system import audit_board_aesthetics
from dxf_verify_cache import build_or_load_dxf_verify_cache, raw_closed_dxf_rings
from north_arrow import audit_board_symbol
from surface_profiles import finish_info
from road_context import build_road_context, read_road_sources


def digest(file):
    with Path(file).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def region(rings):
    result=GeometryCollection()
    for ring in rings:
        result=result.symmetric_difference(make_valid(Polygon(ring)))
    return result


def hole_count(shape):
    if shape.geom_type=='Polygon':return len(shape.interiors)
    return sum(hole_count(part) for part in getattr(shape,'geoms',[]))


def closed_dxf_rings(entity, project):
    return [[project(point) for point in ring] for ring in raw_closed_dxf_rings(entity)]


def native_rings(layer,w,h):
    return [[(point.anchor[1]*w,point.anchor[0]*h) for point in sub] for sub in layer.vector_mask.paths]


def require(condition, message):
    if not condition:raise ValueError(message)


def audit_road_context(road,traces,project,ppm,job,names,groups,paths,size):
    staged={group['name']:group['children'] for group in job['layers']}
    protected={key:staged.get(names[key],[]) for key in ('site','water_context')}
    expected,metadata=build_road_context(road['spec'],traces,project,road['frame'],ppm,protected)
    errors=[]
    for key,rows in expected.items():
        layers=groups[names[key]]
        require(len(layers)==len(rows),'Wrong road layer count: '+key)
        for item in rows:
            layer=next(layer for layer in layers if layer.name==item['name'])
            require(layer.kind=='shape' and layer.is_visible(),'Hidden or rasterized road geometry')
            saved=region(native_rings(layer,*size))
            reference=ring_shape(item['loops'])
            error=saved.boundary.hausdorff_distance(reference.boundary)
            require(error<.1 and saved.symmetric_difference(reference).area/ppm**2<.1,
                    'Changed CAD road mask '+key+f' ({error:.3f} px)')
            errors.append(error)
    areas=ring_shape(expected['road_context'][0]['loops'])
    color=bytes.fromhex(staged[names['road_context']][0]['color'])
    veil=staged.get(names.get('surroundings'),[])
    if veil:
        context,=veil
        with Image.open(context['file']) as stamp:
            wash=stamp.convert('RGBA')
    samples={}
    with Image.open(job['preview']) as preview:
        for road_name,axis in zip(metadata['labels'],metadata['paths']):
            name=road_name['text']
            actual=paths.get(axis['name'],[])
            require(len(actual)==len(axis['lines']) and all(len(first)==len(second)
                   and max(math.dist(start,end) for start,end in zip(first,second))<.02
                   for first,second in zip(actual,axis['lines'])),'Changed CAD road axis '+name)
            require(any(layer.kind=='type' and layer.is_visible() and layer.text==name
                        for layer in groups[job['type_group']]),'Missing road name '+name)
            hits=0
            for line in axis['lines']:
                path=shapely.LineString(line)
                for station in np.arange(0,path.length,ppm):
                    point=path.interpolate(station)
                    if not areas.contains(point):
                        continue
                    location=round(point.x),round(point.y)
                    expected_color=color
                    if veil:
                        left,top=location[0]-context['left'],location[1]-context['top']
                        if 0<=left<wash.width and 0<=top<wash.height:
                            overlay=wash.getpixel((left,top))
                            opacity=overlay[3]*context['layer_opacity']/65025
                            expected_color=[round(base*(1-opacity)+tint*opacity) for base,tint in zip(color,overlay)]
                    if max(abs(channel-target) for channel,target in zip(preview.getpixel(location),expected_color))<=3:
                        hits+=1
            require(hits>0,'No visible road surface on exported plan: '+name)
            samples[name]=hits
    return dict(road_names=list(samples),edges=len(road['spec']['edges']),axes=len(metadata['paths']),
                network_m2=metadata['network_m2'],visible_m2=metadata['visible_m2'],excluded_m2=metadata['excluded_m2'],
                max_mask_error_px=max(errors),export_pixel_matches=samples)


def check_layer_pixels(layer, image, left, top):
    x0,y0,x1,y1=layer.bbox
    visible=image.getchannel('A').getbbox()
    if visible:
        l,t,r,b=visible
        require(x0<=left+l and y0<=top+t and x1>=left+r and y1>=top+b,'Cropped source pixels: '+layer.name)
    expected=np.asarray(image.crop((x0-left,y0-top,x1-left,y1-top)).convert('RGBA'))
    actual=np.asarray(layer.topil(apply_icc=False).convert('RGBA'))
    require(np.array_equal(actual[:,:,3],expected[:,:,3]),'Source alpha mismatch: '+layer.name)
    for channel in range(3):
        require(not np.any((actual[:,:,channel]!=expected[:,:,channel]) & (expected[:,:,3]!=0)),'Source RGB mismatch: '+layer.name)


BLEND_MODE_CODE = {
    'normal': b'norm',
    'multiply': b'mul ',
    'screen': b'scrn',
    'overlay': b'over',
}


def audit_source_shadows(job, registration, groups):
    library = registration['library']
    case = (library.get('asset_selection') or {}).get('id')
    custom = (registration.get('applied_style_recipe') or {}).get('custom_preset', {}).get('shadow', {})
    rows = registration['trees'] + registration.get('planting_design', {}).get('trees', [])
    by_handle = {row['handle']: row for row in rows if 'shadow_mode' in row}
    counts = Counter()
    for name in job['tree_groups']:
        for layer in groups[name]:
            if layer.kind != 'pixel':
                continue
            handle = layer.name.split()[0]
            row = by_handle.pop(handle)
            meta = library['crowns'][row['asset_id']]
            bind_source_effect(meta, case)
            require(layer.is_visible() and layer.name.endswith(' ' + row['asset_id']) and
                    row.get('source_layer_id') == meta.get('layer_id') and
                    layer.opacity == meta.get('source_layer_opacity', 255), 'Detached source crown ' + handle)
            if not meta.get('source_shadow'):
                mode = 'source_pixels' if meta.get('source_case_id') and not custom else 'generic'
                require(row['shadow_mode'] == mode and not layer.has_effects(), 'Unexpected tree effect ' + handle)
                counts[mode] += 1
                continue
            expected = dict(meta['source_shadow'])
            scale = row['diameter'] / max(meta['size_px'])
            expected['distance'] *= scale
            expected['size'] = min(250, custom.get('blur_px', expected['size'] * scale))
            if 'opacity' in custom:
                expected['opacity'] = round(custom['opacity'] * 100)
            actual = native_shadow(layer)
            mode = 'custom_fx' if custom else 'native_fx'
            require(row['shadow_mode'] == mode and
                    (not meta.get('source_case_id') or job.get('crown_global_angle') == actual['angle']) and
                    next(iter(layer.effects)).use_global_light == bool(meta.get('source_case_id')) and
                    all(abs(actual[k]-v) < .03 if isinstance(v,(float,int)) else actual[k]==v for k,v in expected.items()),
                    'Reopened Photoshop shadow differs from its source ' + handle)
            counts[mode] += 1
    require(not by_handle, 'Missing source shadow bindings')
    result = dict(modes=dict(counts), verified_stems=sum(counts.values()), global_angle=job.get('crown_global_angle'))
    if proof := job.get('native_shadow_proof'):
        with Image.open(job['preview']) as on, Image.open(proof['file']) as off:
            delta = ImageChops.difference(on.convert('RGB'), off.convert('RGB'))
            result['native_shadow_changed_pixels'] = int(np.count_nonzero(np.asarray(delta).any(axis=2)))
            require(result['native_shadow_changed_pixels'] > 0, 'Native tree effects did not change the proof')
    return result


def audit_crown_shadow(job, psd, groups, shade_name):
    handles = job['crown_shadow_handles']
    tree_groups = job['tree_groups']
    tree_items = [tree for group in job['layers'] if group['name'] in tree_groups for tree in group['children']]
    expected = {tree['name'].split()[0] for tree in tree_items
                if not tree.get('native_shadow') and tree.get('shadow_mode') != 'source_pixels'}
    require(set(handles) == expected and len(handles) == len(expected), 'Incorrect crown shadow tree coverage')
    if not handles:
        require(shade_name not in groups, 'Unexpected generic crown shadow layer')
        return dict(tree_count=0)

    shade = groups[shade_name]
    order = {layer.name: index for index, layer in enumerate(psd)}
    require(all(order[shade_name] < order[name] for name in tree_groups), 'Crown shadow is above the crowns')
    item, = next(group['children'] for group in job['layers'] if group['name'] == shade_name)
    layer, = shade
    require(layer.name == item['name'] and layer.kind == 'pixel' and layer.is_visible(),
            'Missing editable crown shadow layer')
    expected_blend = item.get('blend_mode')
    if expected_blend in BLEND_MODE_CODE:
        require(layer.blend_mode.value == BLEND_MODE_CODE[expected_blend],
                'Changed crown shadow blend mode: ' + layer.name)
    with Image.open(item['file']) as im:
        require(im.getchannel('A').getbbox() is not None, 'Crown shadow layer is empty')
        check_layer_pixels(layer, im, item['left'], item['top'])

    result = dict(tree_count=len(handles), group=shade_name, pixel_readback=True,
                  blend_mode=expected_blend or 'normal')
    if proof := job.get('crown_shadow_proof'):
        require(proof['group'] == shade_name, 'Incorrect crown shadow proof target')
        with Image.open(job['preview']) as on, Image.open(proof['file']) as off:
            require(on.size == off.size, 'Crown shadow toggle proof size mismatch')
            changed = np.asarray(ImageChops.difference(on.convert('RGB'), off.convert('RGB'))).any(axis=2)
            require(changed.any(), 'Crown shadow visibility toggle had no effect')
            result['changed_pixels_on_toggle'] = int(changed.sum())
    return result


def audit_surface_finish(registration, job, groups, size):
    finish = registration.get('surface_finish')
    if not finish:
        return None
    selection = registration['library']['asset_selection']
    expected = finish_info(selection['profile'])
    require(all(finish.get(key) == value for key, value in expected.items()) and finish['case_id'] == selection['id'],
            'Surface treatment does not match the selected style and scale')
    names = registration['group_names']
    group_name = names['finish']
    layers = groups[group_name]
    items = next(row['children'] for row in job['layers'] if row['name'] == group_name)
    require(layers.is_visible() and layers.opacity == 255 and len(layers) == len(finish['domains']) == len(items),
            'Missing or hidden finish layers')
    order = list(groups)
    for lower in ('案例素材 · 原版色样', names['surface']):
        require(lower not in groups or order.index(lower) < order.index(group_name), 'Finish hidden by material')
    require(names['light'] not in groups or order.index(group_name) < order.index(names['light']), 'Finish obscures sunlight')
    shapes = {layer.name: layer for group in groups.values() for layer in group if layer.kind == 'shape'}
    proof = job.get('finish_proof')
    if proof:
        require(proof['group'] == group_name, 'Wrong surface proof target')
        with Image.open(job['preview']) as complete, Image.open(proof['file']) as off:
            require(complete.size == off.size == tuple(size), 'Surface proof size differs')
            delta = ImageChops.difference(complete.convert('RGB'), off.convert('RGB')).crop(proof['frame'])
            union = Image.new('L', delta.size)
    domains = {}
    for item, layer in zip(items, layers, strict=True):
        domain = item['domain']
        require(domain not in domains and item['style_id'] == selection['profile'] and item['case_id'] == selection['id']
                and layer.name == item['name'] and layer.name.endswith(expected[domain]) and layer.is_visible()
                and layer.opacity == 255, 'Changed preset finish '+layer.name)
        with Image.open(item['file']) as stamp:
            check_layer_pixels(layer, stamp, item['left'], item['top'])
            alpha = stamp.getchannel('A')
        objects = registration['presentation']['domain_objects'][domain]
        faces, holes = [[dict(loops=native_rings(shapes[key], *size)) for key in part] for part in objects]
        area = mask_for(faces, holes, (item['left'], item['top'], item['left']+alpha.width, item['top']+alpha.height))
        require(not ImageChops.subtract(alpha, area.filter(ImageFilter.MaxFilter(3))).getbbox(),
                'Finish outside visible CAD surface: '+layer.name)
        painted = alpha.width*alpha.height-alpha.histogram()[0]
        require(painted > 0, 'Invisible surface finish: '+layer.name)
        record = dict(name=layer.name, pixels=painted)
        if proof:
            offset = (item['left']-proof['frame'][0], item['top']-proof['frame'][1])
            support = alpha.point(lambda value: 255 if value else 0)
            union.paste(255, offset, support)
            local = delta.crop((*offset, offset[0]+alpha.width, offset[1]+alpha.height))
            changed = np.any(np.asarray(local) != 0, axis=2) & (np.asarray(support) > 0)
            record['changed_on_toggle'] = int(changed.sum())
            require(record['changed_on_toggle'] > 0, 'No visible finish change in '+domain)
        domains[domain] = record
    require(list(domains) == finish['domains'], 'Finish domain mismatch')
    if proof:
        delta.paste((0, 0, 0), (0, 0), union)
        require(delta.getbbox() is None, 'Surface finish changed pixels outside the two masks')
    return dict(expected, case_id=selection['id'], domains=domains)


def audit_crown_tones(job,groups,site,frame,size):
    canopy=Image.new('L',site.size)
    masks={}
    for section in job['layers']:
        name=section['name']
        if name not in job['tree_groups']:
            continue
        group=groups[name]
        curves=section['crown_curves']
        require(group.is_visible() and group.blend_mode.value==b'norm','Crown curves must be isolated')
        require([item['name'] for item in curves]==job['crown_tones'],'Incomplete canopy controls')
        artwork=list(group)[:-len(curves)]
        require(len(artwork)==len(section['children']),'Changed crown layer count')
        for layer in artwork:
            require(layer.kind=='pixel' and layer.is_visible(),'Crown not individually visible')
            alpha=layer.topil(apply_icc=False).convert('RGBA').getchannel('A')
            canopy.paste(255,(layer.left-frame[0],layer.top-frame[1]),alpha)
        for item,layer in zip(curves,list(group)[-len(curves):],strict=True):
            require(layer.kind=='curves' and layer.name==item['name'] and layer.is_visible() and
                    layer.blend_mode.value==b'lum ' and layer.opacity==255,'Missing native luminosity curve')
            require(layer.data.data[0]==[(0,0),(item['curve_midpoint'],128),(255,255)],'Crown curve changed')
            require(layer.has_mask() and not layer.mask.disabled and layer.mask.background_color==0,
                    'Missing site-clipped tree mask')
            actual=Image.new('L',size)
            actual.paste(layer.mask.topil(real=False),(layer.mask.left,layer.mask.top))
            with Image.open(item['mask_file']) as expected:
                require(not ImageChops.difference(actual.crop(frame),expected).getbbox(),'Crown mask pixels changed')
            masks[item['role']]=actual.crop(frame)
            actual.paste(0,tuple(frame),site.filter(ImageFilter.MaxFilter(3)))
            require(not actual.getbbox(),'Tree emphasis extends beyond project boundary')
    proof=job.get('crown_tone_proof')
    report=dict(groups=len(job['tree_groups']),curves=job['expected']['adjustments'],layers={})
    if job.get('speed_profile')=='strict':
        require(proof and proof['frame']==frame,'Missing native crown toggle proof')
    if not proof:
        return report
    with Image.open(job['preview']) as complete,Image.open(proof['file']) as disabled:
        require(complete.size==disabled.size==tuple(size),'Crown toggle proof dimensions changed')
        difference=ImageChops.difference(complete.convert('RGB'),disabled.convert('RGB'))
        on=np.asarray(complete.crop(frame).convert('RGB'))
        off=np.asarray(disabled.crop(frame).convert('RGB'))
    difference.paste((0,0,0),tuple(frame),site.filter(ImageFilter.MaxFilter(3)))
    require(not difference.getbbox(),'Crown adjustment affects the surroundings or layout')
    for role,mask in masks.items():
        sample=(np.asarray(mask)>=201)&(np.asarray(canopy)>=128)
        visible,hidden=on[sample],off[sample]
        changed=np.any(visible!=hidden,axis=1)
        record=dict(samples=int(sample.sum()),samples_changed=int(changed.sum()))
        report['layers'][role]=record
        if record['samples']<50:
            continue
        values=visible@[.2126,.7152,.0722]
        delta=float(np.median(values-hidden@[.2126,.7152,.0722]))
        require(delta>0 if role=='crown_primary' else delta<0,'Crown emphasis missing or reversed: '+role)
        record.update(median_luma=round(float(np.median(values)),2),toggle_delta=round(delta,2))
    return report


def audit_hierarchy(registration,job,groups,size):
    policy=registration.get('visual_hierarchy')
    if not policy:
        return None
    names=registration['group_names']
    frame=policy['frame']
    shapes={layer.name:layer for group in groups.values() for layer in group if layer.kind=='shape'}
    staged={item['name']:item['loops'] for group in job['layers'] for item in group['children'] if 'loops' in item}
    def faces(keys):
        result=[]
        for key in keys:
            rings=native_rings(shapes[key],*size)
            source=staged[key]
            if len(source)==len(rings) and all(len(first)==len(second) for first,second in zip(source,rings)):
                require(all(np.allclose(first,second,atol=.01,rtol=0) for first,second in zip(source,rings)),
                        'Shifted focus boundary: '+key)
                rings=source
            result.append(dict(loops=rings))
        return result
    site=mask_for(faces(policy['site']),[],frame)
    lawns,holes=registration['presentation']['domain_objects']['lawn']
    lawn=ImageChops.multiply(site,mask_for(faces(lawns),faces(holes),frame))
    report=dict(anchors=policy.get('anchors',[]),radius_m=policy['radius_m'],layers={})
    brightness={}
    areas=[('focus',lawn),('surroundings',ImageChops.invert(site))]
    if policy.get('shrub_geometry'):
        shrubs,barriers=policy['shrub_geometry']
        areas.append(('shrubs',ImageChops.multiply(site,mask_for(faces(shrubs),faces(barriers),frame))))
    if job.get('crown_tones'):
        report['crowns']=audit_crown_tones(job,groups,site,frame,size)
    for key,area in areas:
        group_name=names[key]
        items=next((section['children'] for section in job['layers'] if section['name']==group_name),[])
        if not items:
            continue
        group=groups[group_name]
        require(group.is_visible() and group.opacity==255 and len(group)==len(items),'Missing focus layer group')
        allowed=area.filter(ImageFilter.MaxFilter(3))
        proof=job.get(key+'_proof')
        if job.get('speed_profile')=='strict':
            require(proof and proof['group']==group_name and proof['frame']==frame,'Missing hierarchy proof: '+key)
        if proof:
            with Image.open(job['preview']) as complete, Image.open(proof['file']) as disabled:
                require(complete.size==disabled.size==tuple(size),'Focus proof size differs')
                difference=ImageChops.difference(complete.convert('RGB'),disabled.convert('RGB'))
                on=complete.crop(frame).convert('RGB')
                off=disabled.crop(frame).convert('RGB')
            difference.paste((0,0,0),tuple(frame),allowed)
            require(not difference.getbbox(),'Unexpected change beyond '+group_name)
        for item,layer in zip(items,group,strict=True):
            role=item['role']
            require(layer.is_visible() and layer.name==item['name'] and abs(layer.opacity-item['layer_opacity'])<=1
                    and layer.blend_mode.value==BLEND_MODE_CODE[item['blend_mode']], 'Changed hierarchy layer: '+role)
            with Image.open(item['file']) as stamp:
                check_layer_pixels(layer,stamp,item['left'],item['top'])
                alpha=Image.new('L',area.size)
                alpha.paste(stamp.getchannel('A'),(item['left']-frame[0],item['top']-frame[1]))
            require(not ImageChops.subtract(alpha,allowed).getbbox(),'Out of bounds: '+role)
            record=dict(pixels=sum(alpha.histogram()[1:]))
            report['layers'][role]=record
            if not proof:
                continue
            strong=np.asarray(alpha)[::3,::3]>=201
            if not strong.any():
                continue
            visible=np.asarray(on)[::3,::3][strong].astype(np.float32)
            hidden=np.asarray(off)[::3,::3][strong].astype(np.float32)
            changed=np.any(visible!=hidden,axis=1)
            record['samples_changed']=int(changed.sum())
            if changed.sum()<50:
                continue
            visible,hidden=visible[changed],hidden[changed]
            if role=='context':
                paper=np.array(list(bytes.fromhex(policy['paper'])))
                ratio=np.abs(visible-paper).mean()/max(.01,np.abs(hidden-paper).mean())
                opacity=item['layer_opacity']/255
                if 'context_opacity' in policy:
                    require(policy['context_opacity']==item['layer_opacity']<=round(.30*255),'Excessive exterior fade')
                require(1-opacity-.045<=ratio<=1-.78*opacity+.045 and ratio<1,
                        f'Context lost detail or was not subdued: {ratio:.3f}')
                record['paper_distance_ratio']=round(float(ratio),3)
            else:
                on_value=visible@[.2126,.7152,.0722]
                off_value=hidden@[.2126,.7152,.0722]
                delta=float(np.median(on_value-off_value))
                require(delta>0 if role.endswith('primary') else delta<0,'Reversed vegetation emphasis: '+role)
                brightness[role]=float(np.median(on_value))
                record.update(median_luma=round(brightness[role],2),toggle_delta=round(delta,2))
    if 'primary' in brightness and 'backdrop' in brightness:
        gap=brightness['primary']-brightness['backdrop']
        require(gap>0,'Lawn background is brighter than the main focus')
        report['lawn_luma_gap']=round(gap,2)
    return report


def audit_lighting(presentation, job, names, groups, size):
    sections={names['light'],names.get('atmosphere')}
    shapes={l.name:l for group in groups.values() for l in group if l.kind=='shape'}
    items=[item for group in job['layers'] if group['name'] in sections for item in group['children']]
    saved={layer.name:layer for name in sections if name in groups for layer in groups[name]}
    checked={}
    for item in items:
        layer=saved[item['name']]
        if item.get('atmosphere_layer'):
            expected_opacity=item.get('layer_opacity',255)
            require(layer.is_visible() and layer.opacity==expected_opacity,'Changed atmosphere plate '+layer.name)
            if item.get('blend_mode') in BLEND_MODE_CODE:
                require(layer.blend_mode.value==BLEND_MODE_CODE[item['blend_mode']],'Changed atmosphere blending '+layer.name)
            with Image.open(item['file']) as stamp:
                check_layer_pixels(layer,stamp,item['left'],item['top'])
            checked[layer.name]=dict(domain='style_atmosphere',blend_mode=item.get('blend_mode','normal'),opacity=layer.opacity)
            continue
        expected_opacity = item.get('layer_opacity', 255)
        require(layer.is_visible() and abs(layer.opacity - expected_opacity) <= 1,
                'Changed light plate '+layer.name)
        expected_blend = item.get('blend_mode', 'normal')
        if item.get('global_light_layer') and expected_blend in BLEND_MODE_CODE:
            require(layer.blend_mode.value == BLEND_MODE_CODE[expected_blend],
                    'Changed global light blend mode '+layer.name)
        box=layer.bbox
        with Image.open(item['file']) as stamp:
            check_layer_pixels(layer,stamp,item['left'],item['top'])
            alpha=stamp.getchannel('A').crop((box[0]-item['left'],box[1]-item['top'],box[2]-item['left'],box[3]-item['top']))
        domain=presentation['domain_objects'][item['domain']]
        objects,holes=([{'loops':native_rings(shapes[name],*size)} for name in part] for part in domain)
        # A vector knot stored in 8.24 fixed point can lie on the other side of a pixel edge.
        allowed=mask_for(objects,holes,box).filter(ImageFilter.MaxFilter(3))
        require(ImageChops.subtract(alpha,allowed).getbbox() is None,'Effect outside native footprint '+layer.name)
        values=np.asarray(alpha); inside=values[values>0]
        require(len(inside)>0 and inside.max()>inside.min(),'Empty or flat light plate '+layer.name)
        entry=dict(domain=item['domain'],alpha_percentiles=np.percentile(inside,[10,50,90]).round(1).tolist(),
                   visible_pixels=len(inside))
        if item.get('global_light_layer'):
            entry.update(blend_mode=expected_blend, opacity=layer.opacity, role=item.get('role'))
        checked[layer.name]=entry
    return checked


def visible_brush_changes(job, registration, groups, size):
    proof=job['light_proof']
    frame=proof['frame']
    with Image.open(job['preview']) as on, Image.open(proof['file']) as off:
        require(on.size==off.size==tuple(size),'Wrong Photoshop layer-toggle proof dimensions')
        diff=ImageChops.difference(on.crop(frame).convert('RGB'),off.crop(frame).convert('RGB'))
    change=np.asarray(diff).max(axis=2)
    details=registration['presentation']
    brush=details.get('native_brush') or {}
    originals={}
    if brush.get('source'):
        require(digest(brush['source'])==brush['sha256'],'Native brush PSD fingerprint changed')
        source=PSDImage.open(brush['source'])
        originals={l.name:l for l in source if l.kind=='pixel'}
    shapes={l.name:l for group in groups.values() for l in group if l.kind=='shape'}
    evidence={}
    for domain,selections in details['domain_objects'].items():
        if domain=='water' and (registration.get('surface_finish') or {}).get('wash')==0:
            require(not any(item.get('domain')=='water' for section in job['layers'] for item in section['children']
                            if section['name']==proof['group']), 'Flat water received an unrelated brush layer')
            continue
        if domain == 'lawn' and details.get('original_case_turf') and not details.get('global_lawn_lighting'):
            continue
        if domain != 'lawn' and not originals:
            continue
        if not selections[0]:
            continue
        rings=([{'loops':native_rings(shapes[key],*size)} for key in selection] for selection in selections)
        mask=np.asarray(mask_for(*rings,frame))>0
        if not mask.any():
            continue
        values=change[mask]
        require(values.max()>1,'Brush group is invisible in the exported '+domain)
        evidence[domain]=dict(pixels=len(values),changed=int(np.count_nonzero(values)),
                              changed_by_2_or_more=int(np.count_nonzero(values>=2)),
                              unchanged_fraction=round(float(np.mean(values==0)),5))
        grain=brush.get('water_grain')
        if domain=='water' and grain:
            native_stamp=originals[grain['native_layer']].topil(apply_icc=False).convert('L').crop(grain['source_box_px'])
            width=max(1,round(grain['width_m']*registration['cad_to_sheet'][0][0]))
            origin=list(map(round,registration['source_to_sheet'][1:]))
            require(grain['widths_px']==[width,round(width*1.49)] and grain['origin_px']==origin,
                    'Water-grain swatch scale or registration differs')
            field=water_grain_field(native_stamp,width,frame,origin)
            saved={l.name:l for l in groups[proof['group']]}
            matches={}
            for name,sign in [('水面细纹 · 喷溅暗粒',-1),('水面细纹 · 喷溅浅粒',1)]:
                layer=saved[name]
                x,y,r,b=layer.bbox
                box=(x-frame[0],y-frame[1],r-frame[0],b-frame[1])
                source_delta=np.asarray(field.crop(box),dtype=np.int16)-128
                alpha=np.asarray(layer.topil(apply_icc=False).convert('RGBA').getchannel('A'))
                painted=alpha>0
                require(np.any(painted) and np.all(source_delta[painted]*sign>0),'Native water-grain pixels differ: '+name)
                matches[name]=int(np.count_nonzero(painted))
            evidence[domain]['native_grain_signed_pixels']=matches
        if domain=='lawn' and brush.get('signed_luminance') and 'Grass' in originals:
            base=np.asarray(originals['Grass'].topil(apply_icc=False).convert('L'),dtype=np.int16)
            for name,sign in (('Dodge',1),('Burn',-1)):
                if name not in brush['signed_luminance']:
                    continue
                edited=np.asarray(originals[name].topil(apply_icc=False).convert('L'),dtype=np.int16)
                delta=((edited-base)*sign)[mask]
                require(delta.min()>=-1 and delta.max()>1,'Missing native tonal edits '+name)
                reference=brush['signed_luminance'][name]
                # Native vector-mask quantization may affect the last row of a boundary pixel.
                require(abs(np.count_nonzero(delta>0)-reference['pixels'])<=max(10,mask.sum()*.0001),
                        'Native stroke coverage differs from the recorded source '+name)
    return evidence


def audit_global_light(job, registration, groups, size):
    """Verify global sunlight alignment across shadows and measurable lawn light/slope response."""
    pres = registration.get('presentation') or {}
    light = pres.get('global_light')
    lawn_meta = pres.get('global_lawn_lighting')
    if not light or not lawn_meta:
        return None
    sdx, sdy = light['shadow_dir']
    norm_s = math.hypot(sdx, sdy)
    require(math.isfinite(norm_s) and abs(norm_s - 1.0) < 1e-3, 'Invalid global light unit vector')

    # Verify all facility shadows align with the single global shadow_dir.
    aligned_facilities = 0
    for item in (registration.get('site_details') or {}).get('footprints', ()):
        shadow = item.get('shadow')
        if not shadow:
            continue
        ox, oy = shadow['offset_px']
        olen = math.hypot(ox, oy)
        require(olen > 0, 'Zero-length facility shadow offset: ' + item['name'])
        cos_sim = (ox * sdx + oy * sdy) / olen
        require(cos_sim > 0.999, 'Facility shadow direction diverges from global light: ' + item['name'])
        aligned_facilities += 1

    result = dict(
        global_light=light,
        aligned_facility_shadows=aligned_facilities,
        drainage_slope_pct=lawn_meta.get('drainage_slope_pct'),
        parcel_count=lawn_meta.get('parcel_count'),
        contoured_parcels=lawn_meta.get('contoured_parcels'),
    )
    proof = job.get('light_proof')
    light_group_name = registration['group_names']['light']
    if proof and light_group_name in groups:
        frame = proof['frame']
        fw, fh = frame[2] - frame[0], frame[3] - frame[1]
        with Image.open(job['preview']) as on_im, Image.open(proof['file']) as off_im:
            on_rgb = np.asarray(on_im.crop(frame).convert('RGB'), dtype=np.float32)
            off_rgb = np.asarray(off_im.crop(frame).convert('RGB'), dtype=np.float32)
        on_luma = 0.299 * on_rgb[..., 0] + 0.587 * on_rgb[..., 1] + 0.114 * on_rgb[..., 2]
        off_luma = 0.299 * off_rgb[..., 0] + 0.587 * off_rgb[..., 1] + 0.114 * off_rgb[..., 2]
        delta_luma = on_luma - off_luma
        items = next(g['children'] for g in job['layers'] if g['name'] == light_group_name)
        role_masks = {}
        for item in items:
            role = item.get('role')
            if not (item.get('global_light_layer') and role):
                continue
            canvas = Image.new('L', (fw, fh), 0)
            with Image.open(item['file']) as stamp:
                canvas.paste(stamp.getchannel('A'), (item['left'] - frame[0], item['top'] - frame[1]))
            role_masks[role] = np.asarray(canvas, dtype=np.uint8)

        exposed = np.abs(delta_luma) > 0.25
        if 'terrain_sunlit_slope' in role_masks and 'terrain_back_slope' in role_masks:
            canopy_a = role_masks.get('canopy_shade', np.zeros((fh, fw), dtype=np.uint8))
            sun_sel = (role_masks['terrain_sunlit_slope'] >= 55) & (canopy_a < 25) & exposed
            back_sel = (role_masks['terrain_back_slope'] >= 55) & (canopy_a < 25) & exposed
            if np.any(sun_sel) and np.any(back_sel):
                sun_delta = float(np.median(delta_luma[sun_sel]))
                back_delta = float(np.median(delta_luma[back_sel]))
                require(sun_delta > 0.5 and back_delta < -0.5,
                        f'Terrain slope lighting sign mismatch: sunlit={sun_delta:.2f}, back={back_delta:.2f}')
                result['terrain_sunlit_luma_delta'] = round(sun_delta, 2)
                result['terrain_back_luma_delta'] = round(back_delta, 2)
                result['terrain_slope_contrast_luma'] = round(sun_delta - back_delta, 2)

        if 'canopy_shade' in role_masks:
            canopy_sel = (role_masks['canopy_shade'] >= 70) & exposed
            if np.any(canopy_sel):
                canopy_delta = float(np.median(delta_luma[canopy_sel]))
                require(canopy_delta < -2.0,
                        f'Canopy shade did not darken leeward lawn: delta={canopy_delta:.2f}')
                result['canopy_shade_luma_delta'] = round(canopy_delta, 2)
                result['canopy_exposed_pixels'] = int(np.count_nonzero(canopy_sel))
    return result


def audit_lawn_overlay(job, registration, groups, size, base=False):
    proof=job['lawn_base_proof' if base else 'overlay_proof'];frame=proof['frame']
    group=groups[proof['group']]
    require(group.is_visible() and group.blend_mode.value==b'pass','Lawn overlay group must pass through')
    items=next(g['children'] for g in job['layers'] if g['name']==group.name)
    layers={l.name:l for l in group}
    require(len(items)==len(layers)>0,'Missing native lawn layers')
    native_shapes={l.name:l for g in groups.values() for l in g if l.kind=='shape'}
    # Reconstruct legal grass from the saved CAD masks, including planting holes.
    geometry=registration['presentation']['domain_objects']['lawn']
    records={g['name']:g['children'] for g in job['layers']}
    fields=records.get(registration['group_names']['fields'],[])
    eligible,barriers=lawn_faces(fields,registration['library']['render_recipe'],
                                  registration['presentation'].get('lawn_exclusions', ()))
    allowed_names={row['name'] for row in eligible}
    if base:
        require(len(items)==1 and 'texture_grid' in items[0], 'Expected one registered base texture')
    else:
        require(all(o['bed'] in allowed_names for o in items),'Overlay on a non-lawn field')
    excludes=list(dict.fromkeys(geometry[1]+[l.name for l in groups.get(registration['group_names']['planting'],[])]
                                +[row['name'] for row in barriers]))
    holes=[{'loops':native_rings(native_shapes[n],*size)} for n in excludes]
    names = allowed_names if base else [o['bed'] for o in items]
    legal=mask_for([{'loops':native_rings(native_shapes[n],*size)} for n in names],holes,frame)
    support=Image.new('L',legal.size)
    sources={}
    tiles={}
    for item in items:
        layer=layers[item['name']]
        require(layer.is_visible() and layer.blend_mode.value==b'over' and layer.opacity==item['layer_opacity'],
                'Native Overlay or source opacity changed on '+layer.name)
        require(layer.has_mask() and not layer.mask.disabled,'Editable lawn layer mask missing: '+layer.name)
        x,y=item['left'],item['top']
        with Image.open(item['mask_file']) as expected:
            mask=layer.mask.topil(real=False,layer_sized=True)
            require(mask is not None and layer.bbox==(x,y,x+expected.width,y+expected.height) and
                    np.array_equal(np.asarray(mask),np.asarray(expected)), 'Lawn mask differs: '+layer.name)
        path=item['texture_source']
        if path not in sources:
            sources[path]=digest(path)
        require(sources[path]==item['texture_sha256'],'Supplied lawn source differs')
        if job.get('lawn_base_proof'):
            grid=item['texture_grid']
            ax,ay=grid['anchor_cad_m']
            mx,my=registration['cad_to_sheet']
            origin=[round(mx[0]*ax+mx[1]*ay+mx[2]),round(my[0]*ax+my[1]*ay+my[2])]
            require(grid['origin_px']==origin and grid['width_px']==max(1,round(grid['width_m']*abs(mx[0]))),
                    'Lawn texture is not registered at the recorded CAD scale')
            base_row=records[job['lawn_base_proof']['group']][0]
            require(grid==base_row['texture_grid'], 'Detail and base use different lawn grids')
            key=(path,grid['width_px'])
            if key not in tiles:
                tiles[key]=lawn_tile(*key)
            rgb=texture_window(tiles[key],layer.bbox,origin)
        else:
            # Earlier work directories fitted a separate crop to each field.
            with Image.open(path) as original:
                rgb=ImageOps.fit(ImageOps.exif_transpose(original).convert('RGB'),mask.size,method=Image.Resampling.LANCZOS)
        require(ImageChops.difference(layer.topil(apply_icc=False).convert('RGB'),rgb).getbbox() is None,
                'Source lawn pixels were altered or flattened: '+layer.name)
        if not base:
            bed=mask_for([{'loops':native_rings(native_shapes[item['bed']],*size)}],holes,layer.bbox)
            require(ImageChops.subtract(mask,bed.filter(ImageFilter.MaxFilter(3))).getbbox() is None,
                    'Lawn Overlay extends beyond the registered grass face: '+layer.name)
        offset=x-frame[0],y-frame[1]
        area=(*offset,offset[0]+mask.width,offset[1]+mask.height)
        support.paste(ImageChops.lighter(support.crop(area),mask),offset)
    on_path = job['overlay_proof']['file'] if base and job.get('overlay_proof') else job['preview']
    with Image.open(proof['file']) as off, Image.open(on_path) as on:
        require(off.size==on.size==tuple(size),'Wrong lawn proof dimensions')
        difference=ImageChops.difference(off.convert('RGB'),on.convert('RGB'))
        bounds=difference.getbbox()
        require(bounds is not None and frame[0]<=bounds[0] and frame[1]<=bounds[1] and
                frame[2]>=bounds[2] and frame[3]>=bounds[3],'Lawn proof changes pixels outside the plan')
        delta=np.asarray(difference.crop(frame)).max(axis=2)
    # Check original registered coordinates without a pixel tolerance, including shared paving edges.
    source_shapes={o['name']:o for rows in records.values() for o in rows if 'loops' in o}
    exact=mask_for(eligible,[source_shapes[n] for n in excludes],frame)
    allowed=(np.asarray(legal.filter(ImageFilter.MaxFilter(3)))>0)&(np.asarray(exact)>0)
    outside=int(np.count_nonzero((delta>0)&~allowed))
    require(np.any(delta>=2) and outside==0,'Lawn Overlay is invisible or changes non-grass pixels')
    require(not np.any((delta>0)&(np.asarray(support)==0)),'Changed pixels outside the saved lawn masks')
    result=dict(group=group.name,layers=len(items),sources={Path(k).name:v for k,v in sources.items()},
                slider_values=sorted({i['layer_opacity'] for i in items}),changed_pixels=int(np.count_nonzero(delta)),
                changed_by_2_or_more=int(np.count_nonzero(delta>=2)),outside_grass_pixels=outside)
    if base:
        missing = int(np.count_nonzero(np.asarray(exact) != np.asarray(support)))
        require(missing == 0, 'Continuous base mask differs from registered turf by '+str(missing)+' pixels')
        require(ImageChops.subtract(support,legal.filter(ImageFilter.MaxFilter(3))).getbbox() is None and
                ImageChops.subtract(legal,support.filter(ImageFilter.MaxFilter(3))).getbbox() is None,
                'Continuous base differs from the saved CAD masks beyond the boundary tolerance')
        result.update(texture_grid=items[0]['texture_grid'], registered_fields=sorted(allowed_names),
                      grass_mask_pixels=int(np.count_nonzero(np.asarray(exact))), mask_mismatch_pixels=missing)
    return result


def audit_linework(job, groups):
    proof = job['linework_proof']
    color = tuple(bytes.fromhex(proof['color']))
    checked = {}
    for name in proof['groups']:
        source = next(g['children'] for g in job['layers'] if g['name']==name)
        saved = {layer.name:layer for layer in groups[name]}
        require(set(saved)=={i['name'] for i in source}, 'Linework layers differ: '+name)
        for item in source:
            layer = saved[item['name']]
            require(layer.is_visible() and layer.opacity==item.get('layer_opacity',255), 'Hidden or faded linework: '+layer.name)
            if layer.kind=='shape':
                fill = layer.tagged_blocks.get_data(Tag.SOLID_COLOR_SHEET_SETTING)[b'Clr ']
                actual = tuple(round(float(fill[key])) for key in (b'Rd  ',b'Grn ',b'Bl  '))
                require(layer.vector_mask is not None and actual==color, 'Wrong court marking colour: '+layer.name)
            else:
                image = layer.topil(apply_icc=False).convert('RGBA')
                mask = image.getchannel('A')
                extrema = ImageStat.Stat(image.convert('RGB'),mask).extrema
                require(mask.getbbox() and extrema==[(v,v) for v in color], 'Wrong CAD stroke colour: '+layer.name)
                with Image.open(item['file']) as source_plate:
                    require(layer.bbox[:2]==(item['left'],item['top']) and
                            ImageChops.difference(mask,source_plate.getchannel('A')).getbbox() is None,
                            'Moved or redrawn CAD stroke: '+layer.name)
        checked[name] = len(saved)
    with Image.open(job['preview']) as on, Image.open(proof['file']) as off:
        require(on.size==off.size==tuple(job['size']), 'Incorrect linework proof size')
        diff = ImageChops.difference(on.convert('RGB'),off.convert('RGB'))
    bounds = diff.getbbox()
    l,t,r,b = proof['frame']
    require(bounds and l<=bounds[0]<bounds[2]<=r and t<=bounds[1]<bounds[3]<=b,'Linework proof is empty or crosses the viewport')
    values = np.asarray(diff.crop(bounds)).max(axis=2)
    require(np.any(values>=2), 'Linework has no visible effect in Photoshop')
    return dict(color='#'+proof['color'],layers=checked,changed_pixels=int(np.count_nonzero(values)),
                changed_by_2_or_more=int(np.count_nonzero(values>=2)))


def audit_reference_details(job, reg, groups, dx, project, dxf_ref=None):
    from ezdxf import bbox as cad_bbox

    proof = job['reference_detail_proof']
    frame, size = proof['frame'], job['size']
    names, spec = reg['group_names'], reg.get('reference_details', {})
    records = {g['name']:g['children'] for g in job['layers']}
    geometry = {key:[dict(name=l.name,loops=native_rings(l,*size)) for l in groups[name] if l.kind=='shape']
                for key,name in names.items() if name in groups}
    shapes = {obj['name']:obj for objects in geometry.values() for obj in objects}
    ppm = abs(reg['cad_to_sheet'][0][0])
    trees = {t['handle']:t for t in reg['trees']+reg.get('planting_design',{}).get('trees',[])}
    lawn_names, lawn_holes = reg['presentation']['domain_objects']['lawn']
    bed_holes = [o for k in BED_OBSTACLES for o in geometry.get(k, [])]
    site = geometry.get('site', [])
    bank_zone = shapely.union_all([ring_shape(o['loops']) for o in site]).boundary.buffer(5.5*ppm)
    near_land = [dict(loops=shape_loops(p)) for p in polygons(bank_zone)]
    sources = reg['detail_sources']
    for info in sources.values():
        require(digest(info['source'])==(info.get('source_sha256') or info['sha256']), 'Detail source fingerprint changed')
        if 'file' in info:
            require(digest(info['file'])==info['png_sha256'],'Herbaceous cutout changed')
    read_source_layers([v for v in sources.values() if 'file' in v],check_pixels=True)
    figure_art, slider = figure_cutouts(sources['figures']['source'],sources['figures']) if 'figures' in sources else ({},None)
    block_rules = {(row['block'],row['layer']) for row in reg['site_details']['linework']
                   if row.get('block') and (not spec or row['name'] in spec.get('fixtures',{}))}
    if dxf_ref is not None:
        expected_inserts = dxf_ref.expected_inserts()
    else:
        expected_inserts = {e.dxf.handle:e.dxf.name for e in dx.modelspace().query('INSERT')
                            if (e.dxf.name,e.dxf.layer) in block_rules}
    fixture_boxes = [l.bbox for l in groups.get(names.get('furniture'),[])]
    person_boxes = []
    with Image.open(job['preview']) as on, Image.open(proof['file']) as off:
        require(on.size==off.size==tuple(size),'Wrong detail toggle proof dimensions')
        change = ImageChops.difference(on.convert('RGB'),off.convert('RGB'))
        bounds = change.getbbox()
        require(bounds and frame[0]<=bounds[0]<bounds[2]<=frame[2] and frame[1]<=bounds[1]<bounds[3]<=frame[3],
                'Reference detail changes outside the map, or the toggle has no effect')
        delta = np.asarray(change.crop(frame)).max(axis=2)
    support = np.zeros(delta.shape,dtype=bool)
    checked, inserts, surfaces = Counter(), {}, {}
    pockets = 0
    for name in proof['groups']:
        group = groups[name]
        saved = {layer.name:layer for layer in group}
        require(group.is_visible() and len(saved)==len(records[name])>0,'Missing visible detail group '+name)
        for item in records[name]:
            layer = saved[item['name']]
            effect = item['effect']
            require(layer.kind=='pixel' and layer.is_visible() and layer.blend_mode.value==b'norm' and
                    layer.opacity==item.get('layer_opacity',255),'Changed detail layer or slider '+layer.name)
            x,y,r,b = layer.bbox
            require(frame[0]<=x<r<=frame[2] and frame[1]<=y<b<=frame[3],'Detail outside the map '+layer.name)
            with Image.open(item['file']) as stamp:
                check_layer_pixels(layer,stamp,item['left'],item['top'])
            alpha = layer.topil(apply_icc=False).convert('RGBA').getchannel('A')
            obj = shapes[item['surface']] if 'surface' in item else None
            if obj:
                surfaces.setdefault(effect,[]).append(obj['name'].split()[0])
            if effect == 'fixture':
                key = item['handle']
                require(key not in inserts and expected_inserts.get(key)==item['block'] and item['facets']>0,
                        'Unknown or repeated CAD detail block '+key)
                inserts[key] = item['block']
                if dxf_ref is not None:
                    ext_min, ext_max = dxf_ref.insert_extents(key)
                    corners = [project(ext_min), project(ext_max)]
                else:
                    ext = cad_bbox.extents([dx.entitydb[key]],fast=True)
                    corners = [project(p) for p in (ext.extmin,ext.extmax)]
                for lo,hi,coords in zip((x,y),(r,b),zip(*corners)):
                    require(min(coords)-1.7*ppm<=lo<=min(coords)+2 and max(coords)-2<=hi<=max(coords)+1.7*ppm,
                            'Fixture plate displaced from its DXF block '+key)
            elif effect in ('dapple','herbaceous','stone_edge','bank','figure'):
                if effect == 'dapple':
                    require(obj['name'] in lawn_names and bool(item['tree_handles']) and
                            set(item['tree_handles'])<=trees.keys(),'Unknown lawn or shadow tree '+layer.name)
                    barriers = [shapes[n] for n in lawn_holes]
                elif effect == 'herbaceous':
                    barriers = bed_holes
                    pockets += item['pockets']
                elif effect == 'bank':
                    barriers = site
                else:
                    barriers = walk_barriers(obj,geometry)
                allowed = mask_for([obj],barriers,layer.bbox)
                if effect in ('bank','stone_edge'):
                    near = near_land if effect=='bank' else [
                        dict(loops=shape_loops(p)) for p in polygons(ring_shape(obj['loops']).boundary.buffer(item['width_m']*ppm+3))]
                    allowed = ImageChops.multiply(allowed,mask_for(near,[],layer.bbox))
                    if effect=='bank':
                        require(min(x-frame[0],y-frame[1],frame[2]-r,frame[3]-b)>0,'Water wash reaches the frame')
                    else:
                        h_key = obj['name'].split()[0]
                        if dxf_ref is not None:
                            h_info = dxf_ref.entity_hatch_info(h_key)
                            require(h_info['dxftype']=='HATCH' and h_info['pattern_name']=='_USER','Illustrated band over a CAD joint pattern')
                        else:
                            entity = dx.entitydb[h_key]
                            require(entity.dxftype()=='HATCH' and entity.dxf.pattern_name=='_USER','Illustrated band over a CAD joint pattern')
                # Allow one pixel of fixed-point quantization on a saved Photoshop vector path.
                require(not ImageChops.subtract(alpha,allowed.filter(ImageFilter.MaxFilter(3))).getbbox(),
                        'Detail outside the registered surface '+layer.name)
                if effect == 'figure':
                    factor,ox,oy = reg['source_to_sheet']
                    expected = figure_stamp(figure_art[item['crop']],item['extent_m']*ppm,item['turn'])
                    cx,cy = item['source_xy']
                    check_layer_pixels(layer,expected,round(cx*factor+ox-expected.width/2),round(cy*factor+oy-expected.height/2))
                    require(layer.opacity==slider,'Figure layer differs from its source opacity')
                    box = shapely.box(x,y,r,b)
                    require(all(box.distance(shapely.Point(t['center']))>t['r'] for t in trees.values()) and
                            all(not box.intersects(shapely.box(*other)) for other in fixture_boxes+person_boxes),
                            'Figure overlaps a tree, fixture or another figure')
                    person_boxes.append(layer.bbox)
            else:
                raise ValueError('Unreviewed reference detail '+effect)
            touched = np.asarray(alpha)>0
            ys,xs = slice(y-frame[1],b-frame[1]),slice(x-frame[0],r-frame[0])
            support[ys,xs] |= touched
            require(np.any(delta[ys,xs][touched]>0),'Detail is invisible in the reopened composite: '+layer.name)
            checked[effect] += 1
    require(inserts==expected_inserts,'One or more original CAD fixtures are missing')
    for effect, key in (('dapple','dapple_lawns'),('herbaceous','planting_faces'),('stone_edge','stone_edges'),('bank','banks')):
        if key in spec:
            require(Counter(surfaces.get(effect,[]))==Counter(spec[key]),'Missing or duplicated '+effect+' surface')
    if 'figures' in spec:
        expected_places = spec['figures']['placements']
        actual_places = [[row['surface'].split()[0],row['source_xy'],row['crop'],row['extent_m'],row['turn']]
                         for row in records[names['figures']]]
        require(actual_places==expected_places,'Changed reviewed figure placements')
    outside = int(np.count_nonzero((delta>0)&~support))
    require(outside==0 and np.any(delta>=2),'Detail toggle changed pixels beyond the saved artwork')
    return dict(groups=len(proof['groups']),layers_by_effect=dict(checked),surfaces=surfaces,
                herb_pockets=pockets,fixture_blocks=inserts,changed_pixels=int(np.count_nonzero(delta)),
                changed_by_2_or_more=int(np.count_nonzero(delta>=2)),outside_layer_pixels=outside)


def audit_crown_coverage(selected, visible):
    allowed = selected['allowed']
    counts = Counter(tree['asset_id'] for tree in visible)
    require(set(counts)<=set(allowed), 'A visible crown is from another CASE')
    missing = [key for key in allowed if not counts[key]]
    eligible = all('crown_options' in tree for tree in visible)
    if eligible:
        for tree in visible:
            pool = tree['crown_options']
            require(tree['asset_id'] in pool and set(pool)<=set(allowed),
                    'Crown conflicts with its size, species or season: '+tree['handle'])
        covered = covered_tree_choices(visible, allowed, 'asset_id')
        require([tree['asset_id'] for tree in visible] == covered,
                'A feasible crown variant is missing or species assignments differ: '+str(missing))
    return dict(counts={key:counts[key] for key in allowed}, unused=missing,
                eligible_slots_checked=eligible, complete=not missing)


def audit_design(plan, entry, job, names, groups, native_paths, size, scale, fixed, library):
    settings=plan['settings']
    palette=settings['style_palette']
    require(digest(palette['source'])==palette['source_sha256'],'Style profile source changed')
    profiles=json.loads(Path(palette['source']).read_text('utf-8'))['profiles']
    profile=next(p for p in profiles if p['id']==palette['profile'])
    roles=profile['plant_roles']
    certified=set(roles['small_crowns']+roles['large_crowns']+roles['accent_crowns'])
    swatches={k:profile['render_preset'][k] for k in ('planting_hex','site_base_hex')}
    if 'scale_catalog' in palette:
        catalog=json.loads(Path(palette['scale_catalog']).read_text('utf8'))
        candidates=catalog['trees']
        if digest(palette['scale_catalog'])!=palette['scale_catalog_sha256']:
            require(not palette.get('asset_case'),'Scale crown catalog changed')
            # Pre-CASE registrations retain each original tree record, including its former approved styles.
            current={r['id']:r for r in candidates}
            candidates=[r for r in library['crowns'].values() if r['id'].startswith('TREE-')]
            for saved in candidates:
                record=current.get(saved['id'],{})
                keys=('source_sha256','png_sha256','layer_path','bbox_px','scale_range','single_tree_usable')
                require(all(k in record and record[k]==saved[k] for k in keys) and
                        digest(saved['source'])==saved['source_sha256'] and digest(saved['file'])==saved['png_sha256'],
                        'Original scale crown changed: '+saved['id'])
        if palette.get('scale') is not None:
            certified.update(r['id'] for r in candidates if palette['profile'] in r['profiles']
                             and r['scale_range'][0]<=palette['scale']<=r['scale_range'][1])
    if palette.get('asset_case',{}).get('format')=='reference_psd':
        selected=library['asset_selection']
        require(palette['asset_case']==selected,'Different original PSD in the planting and drawing')
        bundle = library.get("bundled_assets")
        if bundle:
            require(digest(bundle["file"]) == bundle["sha256"], "Bundled preset inventory changed")
        else:
            catalog=Path(selected['catalog_file'])
            require(digest(catalog)==selected['catalog_sha256'],'Original tree inventory changed')
        certified=set(selected['allowed'])
        swatches={}
        for role,(key,x,y) in selected['ground_samples'].items():
            with Image.open(library['materials'][key]['path']) as texture:
                swatches[role]=bytes(texture.convert('RGB').getpixel((x,y))).hex().upper()
    elif palette.get('asset_case',{}).get('format')=='style_specimen':
        selected=library['asset_selection']
        require(palette['asset_case']==selected,'Different style specimen pack in the planting and drawing')
        catalog=Path(selected['catalog_file'])
        require(digest(catalog)==selected['catalog_sha256'],'Style specimen catalog changed')
        certified=set(selected['allowed'])
    elif palette.get('asset_case'):
        bound=palette['asset_case']
        require(digest(RULES)==palette['case_rules_sha256'],'Style CASE rules changed')
        selected=select_case(palette['profile'],palette['scale'],bound['case'])
        require(bound==selected and library['asset_selection']==bound,'Different drawing and planting material CASE')
        certified=set(selected['allowed'])
        if 'ground_sources' in palette:
            swatches,sources=ground_palette(selected,profile['render_preset'],separate=settings.get('ground_pattern') is not None)
            require(sources==palette['ground_sources'],'Groundcover source roles or sample positions changed')
            if sources and not library.get("bundled_assets"):
                original=SKILL.parent/selected['source']
                require(digest(original)==selected['source_sha256'],'Groundcover source sheet changed')
                sheet=PSDImage.open(original).topil().convert('RGB')
                require(all(bytes(sheet.getpixel(tuple(s['source_xy']))).hex().upper()==swatches[k]
                            for k,s in sources.items()),'Groundcover fill differs from the original PSD pixel')
    require(swatches==palette['swatches'],'Planting swatches differ from the selected style')
    for asset_id in {row['asset_id'] for row in fixed+entry['trees']}:
        meta=library['crowns'][asset_id]
        require(asset_id in certified and digest(meta['file'])==meta['png_sha256'],'Unregistered style motif '+asset_id)
    beds=eligible_beds(board_geometry(job['layers'],names),settings,entry['frame'])
    stamps={t['handle']:t for t in entry['trees']}
    locators=native_paths.get('Design_tree_centers',[])
    require(len(stamps)==len(locators)==len(plan['trees']),'Proposal paths or records missing')
    crowns={}
    for tier in TIERS:
        layers=list(groups.get(names[tier], []))
        require(len(layers)==plan['tier_counts'][tier],'Proposal tier count changed: '+tier)
        crowns.update({layer.name.split()[0]:(layer,tier) for layer in layers})
    require(set(crowns)==set(stamps),'Proposal crown IDs changed')
    rows=plan['trees']
    grades={}
    if 'stock_lots' in plan:
        lots=stock_lots(settings,[plan['tier_counts'][t] for t in TIERS],TIERS,apportion)
        require(lots==plan['stock_lots'],'Stock grade or reference changed')
        grades={(g['species'],g['stock_grade']):g for g in lots}
        require(Counter((t['species'],t['stock_grade']) for t in rows)==
                {key:g['count'] for key,g in grades.items()},'Stock order quantities changed')
    all_crowns=rows+fixed
    points=shapely.points([t['center'] for t in all_crowns]) if all_crowns else []
    index=shapely.STRtree(points)
    max_r=max((t['r'] for t in all_crowns),default=0)
    max_error=0.0
    saved_trees=[]
    for i,(row,path) in enumerate(zip(rows,locators)):
        layer,tier=crowns[row['handle']]
        require(tier==row['tier'] and len(path)==3,'Incorrect proposal tier or locator')
        center=path[1]; radius=math.dist(center,path[0])
        if grades:
            g=grades[row['species'],row['stock_grade']]
            require(g['crown_m']==row['crown_m'] and g['planting_height_m']==row['height_m']
                    and abs(2*radius-g['crown_m']*scale)<.02, 'Saved stock dimensions differ: '+row['handle'])
            factor=tree_symbol_scale(settings,row)
            stamp=stamps[row['handle']]
            require(stamp.get('symbol_scale',1)==factor and stamp['diameter']==max(1,round(2*row['r']*factor)),
                    'Saved tree graphic differs from its display scale: '+row['handle'])
            saved_trees.append(dict(row,center=center,r=radius))
        max_error=max(max_error,math.dist(center,row['center']),abs(row['r']-radius),abs(math.dist(center,path[2])-radius))
        bed=beds[row['bed']]
        pt=shapely.Point(center)
        require(bed.covers(pt) and pt.distance(bed.boundary)+.02>=radius+scale*settings['setback_m'],
                'Proposal crown crossed a bed boundary: '+row['handle'])
        for j in index.query(pt,predicate='dwithin',distance=radius+max_r+scale*settings['gap_m']+.02):
            if j>i:
                require(pt.distance(points[j])+.02>=radius+all_crowns[j]['r']+scale*settings['gap_m'],
                        'Proposal spacing violation: '+row['handle'])
        t=stamps[row['handle']]
        require(t['asset_id']==row['style_asset_id'],'Incorrect seasonal motif')
        check_layer_pixels(layer,crown_image(library['crowns'][t['asset_id']]['file'],t['diameter'],t['turn']),t['left'],t['top'])
    require(max_error<.02,'Moved proposal locator')
    closure=[]
    if 'stock_lots' in plan:
        closure=canopy_checks(settings,beds,saved_trees,fixed)
        require(len(closure)==len(plan['canopy_checks']) and all(
            actual['status']==planned['status'] and actual['status']!='fail' and
            abs(actual['fraction']-planned['fraction'])<.00001 for actual,planned in zip(closure,plan['canopy_checks'])),
            'Saved canopy closure differs from the designated forest type')
    patches={l.name:l for l in groups.get(names['ground'],[])}
    require(len(patches)==len(plan['ground']),'Groundcover layer count changed')
    ground_shapes=[]
    curved_segments=0
    max_handle_error=0.
    for row in plan['ground']:
        layer=patches[row['name']]
        if 'bezier_loops' in row:
            saved=[]
            native=layer.vector_mask.paths
            require(len(native)==len(row['bezier_loops']),'Groundcover ring count changed: '+row['name'])
            for sub,source in zip(native,row['bezier_loops']):
                knots=np.array([[[p[1]*size[0],p[0]*size[1]] for p in (k.preceding,k.anchor,k.leaving)] for k in sub])
                expected_knots=np.asarray(source).reshape(-1,3,2)
                require(knots.shape==expected_knots.shape,'Groundcover knot count changed: '+row['name'])
                error=np.linalg.norm(knots-expected_knots,axis=2).max()
                require(error<.02,'Groundcover cubic handles changed: '+row['name'])
                max_handle_error=max(max_handle_error,float(error))
                curved_segments+=int(np.count_nonzero(np.any(knots[:,2]!=knots[:,1],axis=1) |
                                                      np.roll(np.any(knots[:,0]!=knots[:,1],axis=1),-1)))
                saved.append(flatten_knots(knots,.003))
        else:
            saved=native_rings(layer,*size)
            require(len(saved)==len(row['loops']) and all(len(p)==len(q) and
                    max(math.dist(a,b) for a,b in zip(p,q))<.02 for p,q in zip(saved,row['loops'])),
                    'Groundcover path knots changed: '+row['name'])
        actual=region(saved)
        expected=region(row['loops'])
        # Touching rings can split after fixed-point PSD quantization. Check their filled footprint as well as every knot.
        require(actual.symmetric_difference(expected).area<=.02*expected.length and beds[row['bed']].buffer(.02).covers(actual),
                'Groundcover outline changed: '+layer.name)
        rgb=layer.tagged_blocks.get_data(Tag.SOLID_COLOR_SHEET_SETTING)[b'Clr ']
        color=bytes(round(float(rgb[c])) for c in (b'Rd  ',b'Grn ',b'Bl  ')).hex().upper()
        require(color==row['color']==swatches[row['color_role']],
                'Groundcover color changed: '+row['name'])
        ground_shapes.append(actual)
    combined=shapely.union_all(ground_shapes)
    require(sum(p.area for p in ground_shapes)-combined.area < max(.01,combined.length*.004),
            'Groundcover species masks overlap')
    ground_area=combined.area/scale**2
    bed_area=sum(b.area for b in beds.values())/scale**2
    require(abs(ground_area-settings['ground_cover']*bed_area)<max(.01,bed_area*.0001),'Groundcover area differs')
    return dict(proposal_trees=len(rows),tier_counts=plan['tier_counts'],max_locator_error_px=max_error,
                season=settings['season'],ground_layers=len(patches),ground_area_m2=ground_area,
                ground_cubic_segments=curved_segments,max_ground_handle_error_px=max_handle_error,
                ground_fraction=ground_area/bed_area if bed_area else 0,visible_cad_trees=len(fixed),
                visible_tree_count=len(rows)+len(fixed),color_profile=palette['profile'],ground_swatches=swatches,
                ground_swatch_sources=palette.get('ground_sources',{}),
                stock_grades_verified=len(grades),stock_crowns_verified=len(saved_trees),canopy_checks=closure,
                original_crown_pixels_verified=len(rows)+len(fixed))


def main():
    configure_utf8_stdio()
    t_total = time.perf_counter()
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('work',type=Path);p.add_argument('dxf',type=Path);p.add_argument('--report',type=Path);p.add_argument('--max-boundary-px',type=float,default=.5);p.add_argument('--min-coverage-ratio',type=float,default=0.0,help='Fail if effective explicit fill coverage falls below this fraction (0..1)');p.add_argument('--strict-aesthetic',action='store_true',help='Fail verification if aesthetic_audit reports hard fails or score below threshold');p.add_argument('--verify-level',choices=('fast','balanced','strict'),default='strict',help='Verification depth: fast (structure+composite+aesthetic), balanced (cached DXF+geometry+trees+aesthetic), strict (all proofs)');p.add_argument('--cad-cache',type=Path,default=None,help='Shared cache directory for fingerprinted DXF verification extracts');a=p.parse_args()
    job=json.loads((a.work/'print-job.json').read_text('utf-8'));registration=json.loads((a.work/'registration.json').read_text('utf-8'))
    if a.verify_level == 'strict' and 'speed_profile' in job:
        require(job['speed_profile'] == 'strict' and job.get('run_edit_probe') and job.get('reopen_in_ps')
                and job.get('before') and Path(job['before']).is_file(),
                'Strict verification requires native strict proofs; render with --profile strict')
    require(digest(a.dxf)==registration['source_dxf_sha256'],'DXF fingerprint mismatch')
    t_open = time.perf_counter()
    psd=PSDImage.open(job['output']);w,h=psd.size;matrix=registration['cad_to_sheet']
    def project(pt):return [pt[0]*matrix[0][0]+matrix[0][2],pt[1]*matrix[1][1]+matrix[1][2]]
    res=psd.image_resources.get_data(Resource.RESOLUTION_INFO);dpi=[res.horizontal/65536,res.vertical/65536]
    require([w,h]==job['size'] and all(abs(i-job['dpi'])<.01 for i in dpi),'Sheet metadata mismatch')
    require(bool(psd.image_resources.get_data(Resource.ICC_PROFILE)),'Missing embedded ICC profile')
    group_names=registration['group_names'];group={g.name:g for g in psd if g.is_group()};all_layers=list(psd.descendants());kind_map={'group':'groups','shape':'shapes','type':'texts','pixel':'pixels'}
    kind_map['curves']='adjustments'
    counts={k:0 for k in job['expected']}
    for layer in all_layers:counts[kind_map[layer.kind]]+=1
    require(counts==job['expected'],'Reopened layer counts changed');
    crown_shadow = (audit_crown_shadow(job, psd, group, group_names['shade'])
                    if 'crown_shadow_handles' in job else None)
    if crown_shadow is not None and any('shadow_mode' in t for t in registration['trees'] + registration.get('planting_design', {}).get('trees', [])):
        crown_shadow.update(audit_source_shadows(job, registration, group))
    if job['review_group']:require(not group[job['review_group']].visible,'Review frames visible')
    texts={l.name:l for l in group[job['type_group']]};boxes=[]
    require(len(texts)==len(job['texts']),'Text layer names must be unique for reliable lookup')
    for item in job['texts']:
        layer=texts[item.get('name',item['text'])];require(layer.text==item['text'] and layer.is_visible(),'Missing native text '+layer.name)
        l,t,r,b=layer.bbox;require(0<=l<r<=w and 0<=t<b<=h,'Text clipped '+layer.name)
        for n,rect in boxes:
            lx,ty,rx,by=rect;require(min(r,rx)<=max(l,lx) or min(b,by)<=max(t,ty),'Overlapping text '+n+' / '+layer.name)
        boxes.append((layer.name,layer.bbox))
    north_check = audit_board_symbol(psd, job, registration, dict(boxes)) if 'north_arrow' in job else None
    surface_check = audit_surface_finish(registration, job, group, (w,h))
    hierarchy_check = audit_hierarchy(registration,job,group,(w,h))
    if job.get('crown_tones'):
        for name in job['tree_groups']:
            group[name]=[layer for layer in group[name] if layer.kind=='pixel']
    if a.verify_level == 'fast':
        with Image.open(job['preview']) as final:
            final_rgb=final.convert('RGB')
            require(ImageChops.difference(psd.topil(apply_icc=False).convert('RGB'),final_rgb).getbbox() is None,'Embedded composite differs from Photoshop export')
            rms=float(np.asarray(final_rgb.resize((512,362))).std());require(rms>10,'Unexpectedly blank board')
        cov=registration.get('coverage_audit') or {}
        eff_cov=cov.get('effective_coverage_ratio',cov.get('coverage_ratio'))
        if a.min_coverage_ratio>0:
            require(eff_cov is not None and eff_cov>=a.min_coverage_ratio,f"Effective fill coverage {eff_cov} is below required {a.min_coverage_ratio:.3f}")
        trees_cnt=len(group.get(job['tree_group'],[]))+sum(len(group.get(group_names[t],[])) for t in TIERS if group_names.get(t) in group)
        style=registration['library']
        report=dict(output=Path(job['output']).name,sha256=digest(job['output']),bytes=Path(job['output']).stat().st_size,size=[w,h],dpi=dpi,profile=job['profile'],counts=counts,
                    verify_level='fast',dxf_verify_cache_hit=False,cad_regions=len(registration['geometry']),max_boundary_px=None,individual_trees=trees_cnt,
                    native_png_before_after_equal=None,embedded_composite_equal=True,type_bounds_no_overlap=True,
                    site_fill_coverage_ratio=cov.get('coverage_ratio'),active_design_coverage_ratio=cov.get('active_design_coverage_ratio'),
                    effective_fill_coverage_ratio=eff_cov,asset_guardrails=style.get('guardrail_checks'),
                    applied_style_recipe=registration.get('applied_style_recipe'),
                    source_dwg_sha256=registration['source_dwg_sha256'],source_dxf_sha256=registration['source_dxf_sha256'])
        if crown_shadow is not None:
            report['crown_shadow_readback'] = crown_shadow
        if north_check:
            report['north_arrow'] = north_check
        if surface_check:
            report['surface_finish'] = surface_check
        if hierarchy_check:
            report['visual_hierarchy']=hierarchy_check
        preview_path=Path(job['preview']) if job.get('preview') else None
        report['aesthetic_audit']=audit_board_aesthetics(
            preview_path=preview_path,job=job,registration=registration,verify_report=report,expected_size=(w,h),text_bboxes=dict(boxes))
        report['verify_seconds']=round(time.perf_counter()-t_total,3)
        target=a.report or a.work/'audit.json';target.write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf8');print(json.dumps(report,ensure_ascii=False))
        if a.strict_aesthetic:
            aa=report['aesthetic_audit']
            require(aa['passed'],'Aesthetic audit failed: '+('; '.join(aa['hard_fails']) if aa['hard_fails'] else f"score {aa['total_score']}/{aa['pass_threshold']}"))
        return
    dxf_t0 = time.perf_counter()
    dxf_ref, dx = build_or_load_dxf_verify_cache(
        a.dxf, registration['source_dxf_sha256'], registration, a.cad_cache,
        footprint_fn=footprint, ring_points_fn=ring_points)
    dxf_load_s = time.perf_counter() - dxf_t0
    dxf_cache_hit = bool(dxf_ref and dxf_ref.cache_hit)
    shapes={(group_names[r['group']],r['name']):r['handle'] for r in registration['geometry']}
    fills = {(g['name'], i['name']): i['color'] for g in job['layers'] for i in g['children'] if 'loops' in i}
    errors=[];holes=0;qualified=0
    for (g,name),handle in shapes.items():
        layer=next(l for l in group[g] if l.name==name);require(layer.kind=='shape' and layer.vector_mask is not None,'Rasterized geometry '+handle)
        rgb = layer.tagged_blocks.get_data(Tag.SOLID_COLOR_SHEET_SETTING)[b'Clr ']
        color = bytes(round(float(rgb[c])) for c in (b'Rd  ',b'Grn ',b'Bl  ')).hex().upper()
        require(color == fills[g, name].lstrip('#').upper(), 'Changed CAD fill color ' + handle)
        require(not layer.vector_mask.inverted and not layer.vector_mask.disabled, 'Changed CAD fill mask ' + handle)
        expected_rings = dxf_ref.closed_rings(handle, project) if dxf_ref is not None else closed_dxf_rings(dx.entitydb[handle], project)
        expected=region(expected_rings);actual=region(native_rings(layer,w,h));dist=actual.boundary.hausdorff_distance(expected.boundary)
        require(math.isfinite(dist) and dist<=a.max_boundary_px,'CAD boundary mismatch '+handle+f' ({dist:.3f}px)')
        nh=hole_count(expected);require(nh==hole_count(actual),'Changed hole count '+handle);holes+=nh;qualified+=nh>0;errors.append(dist)
    native_paths={};locators=[]
    for k in psd.image_resources:
        if 2000<=k<=2997:
            item=psd.image_resources[k];native_paths[item.name]=[[(pt.anchor[1]*w,pt.anchor[0]*h) for pt in sub] for sub in NativePath.frombytes(item.data) if hasattr(sub,'__len__') and len(sub)>=2]
    locators=native_paths.get('CAD_tree_centers',[])
    court_curves=0
    for court in registration.get('courts',[]):
        persisted=native_paths.get('Court_'+court['insert'],[]);require(len(persisted)==len(court['paths']),'Missing court paths '+court['insert'])
        for path,saved in zip(court['paths'],persisted):
            require(len(path['points'])==len(saved) and max(math.dist(p,q) for p,q in zip(path['points'],saved))<.02,'Changed court marking '+court['insert']);court_curves+=1
    trees={l.name.split()[0]:l for l in group.get(job['tree_group'],[])};src=registration['trees']
    plan=None
    if 'planting_design' in registration:
        plan_file=a.work/'planting-plan.json'
        require(digest(plan_file)==registration['planting_design']['plan_sha256'],'Proposal plan fingerprint changed')
        plan=json.loads(plan_file.read_text('utf-8'))
    visible_cad=src if not plan or plan['settings']['cad_display']=='keep' else []
    native_alpha={}
    if any('layer_opacity' in t for t in visible_cad+registration.get('planting_design',{}).get('trees',[])):
        native_alpha=read_source_layers(registration['library']['crowns'].values(),check_pixels=True)
        tree_layers=dict(trees)
        for tier in TIERS:
            tree_layers.update({l.name.split()[0]:l for l in group.get(group_names[tier],[])})
        for row in visible_cad+registration.get('planting_design',{}).get('trees',[]):
            require(tree_layers[row['handle']].opacity==row['layer_opacity']==native_alpha[row['asset_id']],
                    'Source PSD layer opacity differs '+row['handle'])
    require(len(locators)==len(src) and {t['handle'] for t in visible_cad}==set(trees),'Saved CAD tree set differs')
    tree_errors=[];radius_errors=[];bbox_errors=[]
    designed_paths=native_paths.get('Planting_crown_extents',[])
    if registration.get('stem_design'):
        require(len(designed_paths)==len(visible_cad),'Missing designed crown paths')
        require(digest(registration['stem_design']['schedule'])==registration['stem_design']['schedule_sha256'],
                'Delivered planting schedule differs from its registration')
    designed_by_handle={row['handle']:path for row,path in zip(visible_cad,designed_paths)}
    design_errors=[]
    displayed_rows=visible_cad+registration.get('planting_design',{}).get('trees',[])
    display_errors=[]
    display_paths=native_paths.get('Display_crown_extents',[])
    if display_paths or any('role_symbol_scale' in row and row.get('symbol_scale',1)!=1 for row in displayed_rows):
        require(len(display_paths)==len(displayed_rows),'Missing displayed crown paths')
        for row,path in zip(displayed_rows,display_paths):
            radius=row['r']*row.get('symbol_scale',1)
            require(len(path)==3 and row['diameter']==max(1,round(2*radius)),'Incorrect displayed crown diameter')
            display_errors.extend((math.dist(path[1],row['center']),abs(math.dist(path[0],path[1])-radius),
                                   abs(math.dist(path[2],path[1])-radius)))
        require(max(display_errors)<.1,'Saved display crown paths differ from actual symbols')
    crown_cache={}
    for t,locator in zip(src,locators):
        if dxf_ref is not None:
            tc=dxf_ref.tree_circle(t['handle'])
            require(tc['dxftype']=='CIRCLE','Noncircular CAD symbol '+t['handle'])
            ctr=project(tc['center']);rad=tc['radius']*matrix[0][0]
        else:
            e=dx.entitydb[t['handle']];require(e.dxftype()=='CIRCLE','Noncircular CAD symbol '+t['handle']);ctr=project(e.dxf.center);rad=e.dxf.radius*matrix[0][0]
        tree_errors.append(math.dist(ctr,locator[1]));radius_errors.extend(abs(math.dist(locator[1],p)-rad) for p in (locator[0],locator[2]))
        if t['handle'] in trees:
            if registration.get('stem_design'):
                native=designed_by_handle[t['handle']]
                low,high=t['stock_range_m']
                require(len(native)==3 and low<=t['crown_m']<=high and
                        abs(2*t['r']/matrix[0][0]-t['crown_m'])<1e-5 and abs(t['cad_radius_px']-rad)<.1,
                        'Source or designed crown diameter differs for '+t['handle'])
                extra=[f"{t['graphic_role']}×{t['symbol_scale']:g}"] if t.get('graphic_role') and t.get('symbol_scale',1)!=1 else []
                require(trees[t['handle']].name==' '.join([t['handle'],t['species'],t['planting_form'],
                        f"冠幅{t['crown_m']:g}m",*extra,t['asset_id']]), 'Species, form or size differs on saved layer '+t['handle'])
                design_errors.extend([math.dist(ctr,native[1]),abs(math.dist(native[1],native[0])-t['r']),
                                      abs(math.dist(native[1],native[2])-t['r'])])
            factor=tree_symbol_scale(plan['settings'] if plan else {},t)
            require(t.get('symbol_scale',1)==factor and t['diameter']==max(1,round(2*t['r']*factor)),
                    'Saved CAD tree graphic differs from its display scale: '+t['handle'])
            l,top,r,b=trees[t['handle']].bbox;bbox_errors.append(math.dist(ctr,((l+r)/2,(top+b)/2)))
            ckey=(t['asset_id'],t['diameter'],t['turn'],bool(plan),t.get('defringe'),t.get('desaturate'),t.get('opacity'),t.get('tint_hex'),t.get('tint_strength'),t.get('saturation'),t.get('brightness'))
            expected=crown_cache.get(ckey)
            if expected is None:
                expected=(crown_image(registration['library']['crowns'][t['asset_id']]['file'],t['diameter'],t['turn'])
                          if plan else rendered_crown(t))
                crown_cache[ckey]=expected
            check_layer_pixels(trees[t['handle']],expected,t['left'],t['top'])
    require(max(tree_errors+radius_errors,default=0)<.10,'Tree position or radius changed');require(max(bbox_errors,default=0)<3.1,'Tree artwork off center')
    require(max(design_errors,default=0)<.10,'Designed crown path differs from its nursery diameter')
    design_audit=(audit_design(plan,registration['planting_design'],job,group_names,group,native_paths,(w,h),matrix[0][0],visible_cad,registration['library'])
                  if plan else None)
    site_details = registration.get('site_details', {})
    detail_errors = []
    shadow_errors = []
    for item in site_details.get('footprints', []):
        layer = next(l for l in group[group_names[item['group']]] if l.name == item['name'])
        if dxf_ref is not None:
            rule_key = json.dumps(item['rule'], sort_keys=True, ensure_ascii=False)
            expected = region(dxf_ref.footprint_rings(rule_key, project))
        else:
            _, rings = footprint(dx, item['rule'])
            expected = region([[project(p) for p in ring] for ring in rings])
        actual = region(native_rings(layer,w,h))
        detail_errors.append(actual.boundary.hausdorff_distance(expected.boundary))
        require(layer.is_visible() and hole_count(expected)==hole_count(actual), 'Changed hardscape '+item['name'])
        if shadow := item.get('shadow'):
            shadow_group = group[group_names['facility_shadows']]
            shadow_layer = next(l for l in shadow_group if l.name == shadow['name'])
            require(shadow_layer.is_visible() and shadow_layer.kind == 'shape'
                    and abs(shadow_layer.opacity - shadow['layer_opacity']) <= 1,
                    'Changed editable facility shadow ' + item['name'])
            if shadow.get('blend_mode') in BLEND_MODE_CODE:
                require(shadow_layer.blend_mode.value == BLEND_MODE_CODE[shadow['blend_mode']],
                        'Changed facility shadow blend mode ' + item['name'])
            require(list(psd).index(shadow_group) < list(psd).index(group[group_names[item['group']]]),
                    'Facility shadow is above its silhouette ' + item['name'])
            expected_shadow = facility_shadow_shape(expected, shadow['offset_px'], shadow['frame'], item['role'])
            actual_shadow = region(native_rings(shadow_layer,w,h))
            shadow_errors.append(actual_shadow.boundary.hausdorff_distance(expected_shadow.boundary))
    for pit in site_details.get('planters', []):
        layer = next(l for l in group[group_names['planter_rims']] if l.name == pit['name'])
        if dxf_ref is not None:
            expected = region([dxf_ref.planter_ring(pit[k], project) for k in ('outer','inner')])
        else:
            expected = region([[project(p) for p in ring_points(dx.entitydb[pit[k]])] for k in ('outer','inner')])
        actual = region(native_rings(layer,w,h))
        detail_errors.append(actual.boundary.hausdorff_distance(expected.boundary))
        require(layer.is_visible() and hole_count(actual)==1, 'Lost planter opening '+pit['name'])
    require(all(math.isfinite(e) and e <= a.max_boundary_px for e in detail_errors), 'Changed detail mask')
    require(all(math.isfinite(e) and e <= a.max_boundary_px for e in shadow_errors), 'Changed facility shadow mask')
    hatch_checks = {}
    for record in site_details.get('linework', []):
        expected_group = group_names['detail_lines']
        item = next(i for g in job['layers'] if g['name']==expected_group for i in g['children'] if i['name']==record['name'])
        layer = next(l for l in group[expected_group] if l.name==record['name'])
        if dxf_ref is not None:
            require(layer.is_visible() and all(dxf_ref.entity_layer(h)==record['layer'] for h in record['handles']), 'Changed CAD linework '+record['name'])
        else:
            require(layer.is_visible() and all(dx.entitydb[h].dxf.layer==record['layer'] for h in record['handles']), 'Changed CAD linework '+record['name'])
        with Image.open(item['file']) as im:
            check_layer_pixels(layer, im, item['left'], item['top'])
        if record.get('pattern'):
            alpha = np.asarray(layer.topil(apply_icc=False).convert('RGBA'))[:,:,3]
            left, top = layer.bbox[:2]
            checked = 0
            for handle in record['handles']:
                if dxf_ref is not None:
                    require(dxf_ref.hatch_pattern(handle) == record['pattern'], 'Changed hatch pattern '+handle)
                    for mid in dxf_ref.hatch_midpoints(handle):
                        x, y = project(mid)
                        x, y = round(x)-left, round(y)-top
                        neighborhood = alpha[max(0,y-1):y+2,max(0,x-1):x+2]
                        require(neighborhood.size and neighborhood.max()>8, 'Missing CAD paving seam '+handle)
                        checked += 1
                else:
                    entity = dx.entitydb[handle]
                    require(entity.dxf.pattern_name == record['pattern'], 'Changed hatch pattern '+handle)
                    for start, end in hatch_entity(entity, jiggle_origin=False):
                        if start.distance(end) <= 1e-8:
                            continue
                        x, y = project((start+end)*.5)
                        x, y = round(x)-left, round(y)-top
                        neighborhood = alpha[max(0,y-1):y+2,max(0,x-1):x+2]
                        require(neighborhood.size and neighborhood.max()>8, 'Missing CAD paving seam '+handle)
                        checked += 1
            require(checked==record['paths'], 'Changed hatch segment count')
            hatch_checks[record['pattern']] = checked
    style=registration['library'];surface=group_names['surface'];case_group='案例素材 · 原版色样'
    material_layers=[(g['name'],item) for g in job['layers'] if g['name'] in (surface,case_group) for item in g['children']]
    period_checks={};used_roles={}
    for group_name,item in material_layers:
        names=item['name'].split(' · ');rule=next(r for r in style['render_recipe'] if r['name']==names[0]);source=style['materials'][rule['asset']]
        require(digest(source['path'])==source['sha256'],'Material fingerprint changed: '+rule['asset'])
        layer=next(l for l in group[group_name] if l.name==item['name'])
        if 'finish_opacity' in rule:
            require(layer.is_visible() and abs(layer.opacity-rule['finish_opacity']) <= 1,
                    'Wrong source texture opacity: '+layer.name)
        if rule.get('case_role'):
            selection=style['asset_selection']
            if rule.get('native_material_role') or selection['case']=='native':
                require(rule['asset'] in selection['profile_materials'][rule['native_material_role']],
                        'Unregistered original style material: '+item['name'])
            else:
                tile = selection['roles'][rule['case_role']]['tile']
                if variant := rule.get('original_turf_tile'):
                    preset = load_case_index(INDEX)['cases'][selection['id']]
                    turf_entry = preset['turf'].get(variant) or (
                        preset['turf'].get('deep_shade') if variant == 'shade' else preset['turf'].get('lawn')
                    )
                    require(bool(turf_entry), 'Missing case turf variant: ' + variant)
                    tile = turf_entry['tile']
                require(source['case']==selection['id'] and tile==rule['asset']
                        and source['category']==rule['case_role'],'Cross-case or wrong-role surface: '+item['name'])
            used_roles[rule['name']]=rule['asset']
        with Image.open(item['file']) as raster:
            check_layer_pixels(layer,raster,item['left'],item['top'])
            if rule.get('case_role') and not rule.get('native_material_role'):
                def rgb_codes(im):
                    rgb=np.asarray(im).astype('uint32')
                    return (rgb[...,0]<<16) | (rgb[...,1]<<8) | rgb[...,2]
                with Image.open(source['path']) as swatch:
                    colors=np.unique(rgb_codes(swatch.convert('RGB')))
                for y0 in range(0,raster.height,128):
                    strip=np.asarray(raster.crop((0,y0,raster.width,min(y0+128,raster.height))))
                    require(np.isin(rgb_codes(strip)[strip[...,3]>0],colors).all(),
                            'Case surface contains colors outside its original PSD sample: '+item['name'])
            if (rule.get('layout')=='vegetation' or rule.get('original_turf_tile')) and not source.get('uniform_swatch'):
                period=2*round(matrix[0][0]*rule['display_repeat_m']);row=np.asarray(raster)[::4]
                if row.shape[1]<=period:continue
                valid=(row[:,:-period:3,3]>0)&(row[:,period::3,3]>0)
                if valid.sum()<100:continue
                a1=row[:,:-period:3,1][valid];a2=row[:,period::3,1][valid];correlation=float(np.corrcoef(a1,a2)[0,1]);period_checks[rule['name']]=round(correlation,3)
                require(np.isfinite(correlation) and correlation<.90,'Visible repeating vegetation tile: '+item['name'])
    for d in registration['controls']:
        if dxf_ref is not None:
            ctrl=dxf_ref.control_dim(d['handle'])
            ex=[project(ctrl['defpoint2']),project(ctrl['defpoint3'])];length=math.dist(*ex)/matrix[0][0]
            actual_meas=ctrl['actual_measurement']
        else:
            obj=dx.entitydb[d['handle']];ex=[project(obj.dxf.defpoint2),project(obj.dxf.defpoint3)];length=math.dist(*ex)/matrix[0][0]
            actual_meas=obj.dxf.actual_measurement
        require(max(math.dist(x,y) for x,y in zip(ex,d['pixels']))<.01 and abs(length-actual_meas)<.001,'Scale control '+d['handle'])
        require(all(0<=x<w and 0<=y<h for x,y in ex),'Off-sheet dimension '+d['handle'])
    has_before = bool(job.get('before') and Path(job['before']).is_file())
    with Image.open(job['preview']) as final:
        final_rgb=final.convert('RGB')
        if has_before:
            with Image.open(job['before']) as first:
                require(ImageChops.difference(first.convert('RGB'),final_rgb).getbbox() is None,'Native save/reopen changed pixels')
        require(ImageChops.difference(psd.topil(apply_icc=False).convert('RGB'),final_rgb).getbbox() is None,'Embedded composite differs from reopened Photoshop export')
        rms=float(np.asarray(final_rgb.resize((512,362))).std());require(rms>10,'Unexpectedly blank board')
    cov=registration.get('coverage_audit') or {}
    eff_cov=cov.get('effective_coverage_ratio',cov.get('coverage_ratio'))
    if a.min_coverage_ratio>0:
        require(eff_cov is not None and eff_cov>=a.min_coverage_ratio,f"Effective fill coverage {eff_cov} is below required {a.min_coverage_ratio:.3f}")
    report=dict(output=Path(job['output']).name,sha256=digest(job['output']),bytes=Path(job['output']).stat().st_size,size=[w,h],dpi=dpi,profile=job['profile'],counts=counts,
                verify_level=a.verify_level,dxf_verify_cache_hit=dxf_cache_hit,dxf_load_seconds=round(dxf_load_s,3),
                cad_regions=len(errors),regions_with_holes=qualified,hole_count=holes,max_boundary_px=max(errors),individual_trees=len(trees),max_tree_center_px=max(tree_errors,default=0),
                max_tree_radius_px=max(radius_errors,default=0),max_crown_bbox_center_px=max(bbox_errors,default=0),print_controls_m={c['handle']:round(c['metres'],4) for c in registration['controls']},
                native_png_before_after_equal=(True if has_before else None),embedded_composite_equal=True,type_bounds_no_overlap=True,tree_symbol_origin='Project-supplied plant artwork with registered crown treatment.',source_tree_motifs=len({t['asset_id'] for t in visible_cad+registration.get('planting_design',{}).get('trees',[])}),
                exact_saved_tree_pixel_layers=len(visible_cad)+(design_audit or {}).get('proposal_trees',0),exact_saved_material_plates=len(material_layers),distinct_materials=len({i['name'].split(' · ')[-1] for _,i in material_layers}),vegetation_period_correlation=period_checks,court_marking_lines=court_curves,courts=len(registration.get('courts',[])),geometry_scope='Direct closed CAD objects checked against raw DXF. Presentation faces, clipped planning context and parking infill are separate layers.',
                site_fill_coverage_ratio=cov.get('coverage_ratio'),
                active_design_coverage_ratio=cov.get('active_design_coverage_ratio'),
                effective_fill_coverage_ratio=eff_cov,
                unfilled_zones_over_threshold=len(cov.get('unfilled_zones',[])) if cov else None,
                external_unfilled_zones_over_threshold=len(cov.get('external_unfilled_zones',[])) if cov else None,
                trees_outside_explicit_fill=cov.get('trees_outside_explicit_fill'),
                asset_guardrails=style.get('guardrail_checks'),
                applied_style_recipe=registration.get('applied_style_recipe'),
                source_dwg_sha256=registration['source_dwg_sha256'],source_dxf_sha256=registration['source_dxf_sha256'])
    if registration.get('play_surfaces'):
        textures = next((g['children'] for g in job['layers'] if g['name'] == group_names['play_textures']), [])
        surfaces = {row['handle']: row for row in registration['play_surfaces']}
        checked = Counter()
        for item in textures:
            row = surfaces[item['name'].split()[0]]
            layer = next(l for l in group[group_names['play_textures']] if l.name == item['name'])
            require(layer.is_visible() and not row['locked'] and row['surface'] == item['play_surface'],
                    'Unexpected play surface texture: ' + layer.name)
            with Image.open(item['file']) as texture:
                check_layer_pixels(layer, texture, item['left'], item['top'])
            checked[row['surface']] += 1
        report['play_surface_readback'] = dict(textures=dict(checked), faces=len(surfaces),
                                              pool_sample=used_roles.get('儿童戏水池水面'))
    if road:=site_details.get('road_context'):
        traces=dxf_ref.data['road_sources'] if dxf_ref is not None else read_road_sources(dx,road['spec'])
        report['road_context']=audit_road_context(road,traces,project,matrix[0][0],job,group_names,group,native_paths,(w,h))
    if registration.get('stem_design'):
        centers=shapely.points([row['center'] for row in visible_cad])
        radii=np.array([row['r'] for row in visible_cad])
        displayed_radii=radii*np.array([row.get('symbol_scale',1) for row in visible_cad])
        search=np.maximum(radii,displayed_radii)
        first,second=shapely.STRtree(centers).query(centers,predicate='dwithin',distance=search+max(search))
        pairs=first<second
        distances=shapely.distance(centers[first[pairs]],centers[second[pairs]])+.01
        overlaps=distances < radii[first[pairs]]+radii[second[pairs]]
        graphic_overlaps=distances < displayed_radii[first[pairs]]+displayed_radii[second[pairs]]
        report['stem_design']={**registration['stem_design'],'verified_stems':len(visible_cad),
            'species_counts':dict(Counter(row['species'] for row in visible_cad)),
            'form_counts':dict(Counter(row['planting_form'] for row in visible_cad)),
            'max_design_radius_or_center_error_px':max(design_errors,default=0),
            'resized_from_cad':sum(abs(row['r']-row['cad_radius_px'])>.05 for row in visible_cad),
            'court_intrusions':[row['handle'] for row in visible_cad if row['court_limit_m'] is not None and row['crown_m']>row['court_limit_m']+.001],
            'overlapping_crown_pairs':int(np.count_nonzero(overlaps)),
            'enlarged_by_role':dict(Counter(row.get('graphic_role','单株指定') for row in visible_cad if row.get('symbol_scale',1)>1)),
            'new_display_overlaps':int(np.count_nonzero(graphic_overlaps & ~overlaps)),
            'display_court_intrusions':[row['handle'] for row in visible_cad if row['court_limit_m'] is not None and row['crown_m']*row.get('symbol_scale',1)>row['court_limit_m']+.001],
            'max_display_radius_or_center_error_px':max(display_errors,default=0)}
    if style.get('asset_selection'):
        selected=style['asset_selection']
        visible_rows=visible_cad+registration.get('planting_design',{}).get('trees',[])
        ids={row['asset_id'] for row in visible_rows}
        crown_coverage=audit_crown_coverage(selected,visible_rows)
        if used_roles:
            light = group_names.get('light')
            case_lighting = (registration.get('presentation') or {}).get('case_lighting')
            for lower in (surface,) if case_lighting else (surface, light):
                require(lower not in group or list(group).index(lower)<list(group).index(case_group),
                        'Native case samples are obscured by general materials')
            if case_lighting and light in group:
                require(list(group).index(case_group)<list(group).index(light), 'Case lighting is under the source materials')
        report['asset_case']=dict(id=selected['id'],style=selected['profile'],source=selected.get('source'),
                                  tree_motifs=sorted(ids),crown_coverage=crown_coverage,surfaces=used_roles)
        bundle = style.get("bundled_assets")
        if bundle:
            require(digest(bundle["file"]) == bundle["sha256"], "Bundled preset inventory changed")
            require(all(digest(row["path"]) == row["sha256"] for row in style["materials"].values()),
                    "Bundled preset texture changed")
            report["asset_case"]["asset_source"] = "bundled"
        if selected.get('format')=='reference_psd':
            ref_file = selected["source"] if bundle else next(iter(style['crowns'].values()))['source']
            if not bundle:
                require(digest(ref_file)==selected['source_sha256'] and digest(selected['catalog_file'])==selected['catalog_sha256'],
                        'Tree source or registered original inventory changed')
            if a.verify_level == 'strict' and not bundle:
                original=PSDImage.open(ref_file)
                catalog=json.loads(Path(selected['catalog_file']).read_text('utf8'))
                for key,material in catalog['materials'].items():
                    leaf=original
                    for ix in material['layer_path']:
                        leaf=leaf[ix]
                    require(leaf.layer_id==material['layer_id'],'Wrong original ground layer: '+key)
                    x,y,r,b=material['bbox_px']
                    mode='RGBA' if key=='PARK-GLINT' else 'RGB'
                    if material.get('sampling')=='saved_composite':
                        require(bool(list(leaf.effects)), 'Missing reference finish: '+key)
                        crop=original.topil().crop((x,y,r,b)).convert(mode)
                    else:
                        crop=leaf.topil().crop((x-leaf.left,y-leaf.top,r-leaf.left,b-leaf.top)).convert(mode)
                    with Image.open(style['materials'][key]['path']) as source_tile:
                        require(crop.size==source_tile.size and crop.tobytes()==source_tile.convert(mode).tobytes(),'Surface material differs: '+key)
            plants=visible_cad+registration.get('planting_design',{}).get('trees',[])
            by_handle={t['handle']:t for t in plants}
            for t in plants:
                meta=style['crowns'][t['asset_id']]
                if 'shadow_mode' not in t:
                    expected=dict(meta['source_shadow'])
                    expected['distance']*=t['diameter']/max(meta['size_px'])
                    actual=native_shadow(tree_layers[t['handle']])
                    require(all(abs(actual[k]-v)<.03 if isinstance(v,(float,int)) else actual[k]==v for k,v in expected.items()),
                            'Reopened Photoshop shadow differs from the original '+t['handle'])
                require(meta['source_sha256']==selected['source_sha256'] and not t.get('defringe') and
                        t.get('opacity',1)==1 and not t.get('tint_strength'),'Altered project-reference crown '+t['handle'])
            branch_layers={l.name:l for l in group.get(job.get('branch_group'),[])}
            checked_branches=read_source_layers(style['branch_art'].values(),check_pixels=True)
            for link in job.get('branch_links',[]):
                t=by_handle[link['tree'].split()[0]]
                meta=style['branch_art'][style['crowns'][t['asset_id']]['branch_id']]
                branch=branch_layers[link['branch']]
                require(branch.is_visible() and branch.opacity==checked_branches[meta['id']],'Branch slider changed')
                check_layer_pixels(branch,crown_image(meta['file'],t['diameter'],t['turn']),t['left'],t['top'])
            for inset in job.get('native_insets',[]):
                layer=next(l for l in group[inset['group']] if l.name==inset['name'])
                with Image.open(inset['file']) as saved:
                    check_layer_pixels(layer,saved.convert('RGBA'),*inset['dest'][:2])
            if plan and plan['settings'].get('retained_mix'):
                assignments=plan['settings']['cad_species']
                require(len(assignments)==len(visible_cad) and all(assignments[t['handle']]==t['species'] for t in visible_cad),
                        'Missing original-position species assignment')
            report['original_psd_trees']=dict(source=Path(ref_file).name,source_sha256=selected['source_sha256'],
                exact_native_shadows=len(plants),source_layer_ids=sorted({c['layer_id'] for c in style['crowns'].values()}),
                linked_original_branches=len(branch_layers),source_branch_id=[m['layer_id'] for m in style['branch_art'].values()],
                retained_species=dict(Counter(t.get('species','未标') for t in visible_cad)),
                added_species=dict(Counter(t['species'] for t in registration.get('planting_design',{}).get('trees',[]))))
            report['tree_symbol_origin']='Original Photoshop TREE pixels, source opacity, scaled native drop shadows and registered branch overlays.'
        if selected.get('format')=='plant_pack':
            catalog=Path(selected['catalog_file'])
            require(digest(catalog)==selected['source_sha256'],'Plant-pack catalog changed')
            pack=json.loads(catalog.read_text('utf8'))
            for tree in visible_cad:
                key=tree['asset_id']
                meta=style['crowns'][key]
                require(pack['plants'][key]['role']=='crown' and meta['source_kind']=='transparent_png' and
                        meta['source_sha256']==pack['plants'][key]['sha256'] and tree['layer_opacity']==255 and
                        not tree.get('defringe') and tree.get('opacity',1)==1 and not tree.get('tint_strength'),
                        'Expected an unaltered original pack crown '+tree['handle'])
            detail=registration.get('reference_details',{})
            herbs=detail.get('herb_assets',[])
            for key in herbs:
                require(pack['plants'][key]['role']=='understory' and registration['detail_sources'][key]['source_sha256']==
                        pack['plants'][key]['sha256'],'Understory source differs from the pack')
            textures={r['asset'] for r in style['render_recipe'] if r.get('palette_role') in ('planting','lawn','shade')}
            textures.update([detail['leaf_texture']] if 'leaf_texture' in detail else [])
            for key in textures:
                require(style['materials'][key]['sha256']==pack['materials'][key]['sha256'],'Vegetation surface differs from the pack')
            report['plant_pack_readback']=dict(name=pack['name'],catalog_sha256=selected['source_sha256'],
                crowns=dict(Counter(t['asset_id'] for t in visible_cad)),understory=herbs,textures=sorted(textures))
            report['tree_symbol_origin']='Original transparent PNGs from '+pack['name']
    if crown_shadow is not None:
        report['crown_shadow_readback'] = crown_shadow
    if plan:report.update(planting_design=design_audit,cad_tree_locators=len(locators),individual_trees=design_audit['visible_tree_count'])
    if site_details:
        report['site_detail_readback'] = dict(verified_planters=len(site_details['planters']),
            verified_named_footprints=len(site_details['footprints']), max_detail_boundary_px=max(detail_errors,default=0),
            verified_facility_shadows=len(shadow_errors), max_shadow_boundary_px=max(shadow_errors,default=0),
            cad_line_sources={r['name']:len(r['handles']) for r in site_details['linework']},
            textured_paving_gaps=site_details['paving_gaps'], native_hatch_segments=hatch_checks)
    if native_alpha:
        report['source_artwork_opacity' if 'plant_pack_readback' in report else 'source_psd_layer_opacity']=native_alpha
    if registration.get('presentation') and (group_names['light'] in group or group_names.get('atmosphere') in group):
        report['light_plates']=audit_lighting(registration['presentation'],job,group_names,group,(w,h))
    if job.get('light_proof'):
        report['photoshop_light_toggle']=visible_brush_changes(job,registration,group,(w,h))
    global_light_audit=audit_global_light(job,registration,group,(w,h))
    if global_light_audit is not None:
        report['global_light_readback']=global_light_audit
    if job.get('reference_detail_proof'):
        report['reference_details']=audit_reference_details(job,registration,group,dx,project,dxf_ref=dxf_ref)
    if job.get('overlay_proof'):
        report['lawn_overlay']=audit_lawn_overlay(job,registration,group,(w,h))
    if job.get('lawn_base_proof'):
        if job.get('overlay_proof'):
            require(list(group).index(job['lawn_base_proof']['group'])<list(group).index(job['overlay_proof']['group']),
                    'Turf base must be below the local detail')
        report['lawn_base']=audit_lawn_overlay(job,registration,group,(w,h),base=True)
    if 'plant_pack_readback' in report:
        for role in ('lawn_base','lawn_overlay'):
            if role in report:
                require(set(report[role]['sources'].values())<=
                        {m['sha256'] for m in pack['materials'].values()}, 'Visible lawn source outside the plant pack')
    if job.get('linework_proof'):
        report['linework']=audit_linework(job,group)
    track_group_name = group_names.get('track_edging')
    court_group_name = group_names.get('court_base')
    paint_meta = (registration.get('presentation') or {}).get('paint_summary') or {}
    if track_group_name in group or court_group_name in group:
        ct_summary = {}
        if track_group_name in group:
            track_layers = [l for l in group[track_group_name] if l.kind == 'shape' and l.vector_mask is not None]
            require(len(track_layers) >= 1, 'Track white edging group has no vector mask layer')
            ct_summary['track_edging_layers'] = len(track_layers)
        if paint_meta.get('track_style'):
            ct_summary['track_style'] = paint_meta['track_style']
        if court_group_name in group:
            ct_summary['court_base_layers'] = len([l for l in group[court_group_name] if l.kind == 'shape'])
        if paint_meta.get('court_palettes'):
            ct_summary['court_palettes'] = paint_meta['court_palettes']
        report['courts_and_tracks'] = ct_summary
    preview_path=Path(job['preview']) if job.get('preview') else None
    if a.verify_level == 'strict' and registration.get('presentation',{}).get('reference_review'):
        report['reference_materials']=compare_materials(registration,preview_path,a.work/'意向图材质对照.jpg')
    if north_check:
        report['north_arrow'] = north_check
    if surface_check:
        report['surface_finish'] = surface_check
    if hierarchy_check:
        report['visual_hierarchy']=hierarchy_check
    report['aesthetic_audit']=audit_board_aesthetics(
        preview_path=preview_path,
        job=job,
        registration=registration,
        verify_report=report,
        expected_size=(w,h),
        text_bboxes=dict(boxes),
    )
    report['verify_seconds']=round(time.perf_counter()-t_total,3)
    target=a.report or a.work/'audit.json';target.write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf8');print(json.dumps(report,ensure_ascii=False))
    if a.strict_aesthetic:
        aa=report['aesthetic_audit']
        require(aa['passed'],'Aesthetic audit failed: '+('; '.join(aa['hard_fails']) if aa['hard_fails'] else f"score {aa['total_score']}/{aa['pass_threshold']}"))


if __name__=='__main__':main()

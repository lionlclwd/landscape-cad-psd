"""Prepare Photoshop geometry and registered reference layers from a reviewed landscape DXF map."""
import argparse
import collections
import hashlib
import json
import math
import re
from pathlib import Path

import ezdxf
from ezdxf import bbox, path
from PIL import Image, ImageDraw
from shapely import Point, Polygon, STRtree

from _io_utils import configure_utf8_stdio
from activity_palettes import activity_kind, play_surface
from board_style import linework_color
from cad_scope import plan_boundary, tree_scope
from classify_landscape_cad import is_object_label, verify_project_mapping
from grass_mounds import drawing_mounds, mound_record
from recognize_sports_courts import metric_scale
from north_arrow import direction


def bind_play_labels(objects, labels):
    """Use a short label only inside one registered activity or unclassified surface."""
    candidates = [obj for obj in objects if obj['group'] in ('paving', 'landscape')
                  and activity_kind(obj['source_layer']) != 'sports']
    owners = [obj['handle'] for obj in candidates for _ in obj['loops']]
    rings = [Polygon(ring) for obj in candidates for ring in obj['loops']]
    index = STRtree(rings)
    matches = collections.defaultdict(list)
    for label, position in labels:
        point = Point(position)
        hits = index.query(point, predicate='intersects')
        if any(rings[i].touches(point) for i in hits):
            continue
        counts = collections.Counter(owners[i] for i in hits)
        faces = [handle for handle, count in counts.items() if count % 2]
        if len(faces) == 1:
            matches[faces[0]].append(label)
    for obj in candidates:
        evidence = matches[obj['handle']]
        if evidence and len({play_surface(label) for label in evidence}) == 1 and not play_surface(obj['source_layer']):
            obj['play_label'] = evidence[0]


def write_json(file, value):
    file.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def file_hash(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def xy(point):
    return [float(point[0]), float(point[1])]


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dxf', type=Path)
    parser.add_argument('mapping', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    cfg = json.loads(args.mapping.read_text('utf-8-sig'))
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any((out / f).exists() for f in ('plan-job.json', '景观彩平.psd')):
        raise FileExistsError('Use a new output directory for a different rendering.')
    doc = ezdxf.readfile(args.dxf)
    if cfg.get('source_dwg') and file_hash(Path(cfg['source_dwg'])) != cfg['source_dwg_sha256']:
        raise ValueError('Drawing identity does not match the project map.')
    calibration = verify_project_mapping(doc, args.dxf, args.mapping)
    if calibration['mismatches']:
        raise ValueError('; '.join(calibration['mismatches']))
    if cfg.get('units_note_handle'):
        dwg_note = doc.entitydb[cfg['units_note_handle']].plain_text()
    else:
        dwg_note = cfg['units_basis']
    s = float(cfg['pixels_per_unit'])
    drawing = doc.modelspace()
    extent = bbox.extents([doc.entitydb[h] for h in cfg['frame_handles']]); pad = cfg['margin_units']
    left, top = math.floor(extent.extmin.x-pad), math.ceil(extent.extmax.y+pad)
    w = math.ceil((extent.extmax.x + pad - left)*s); h = math.ceil((top - extent.extmin.y + pad)*s)
    if not 0 < s or min(w,h) <= 0 or max(w,h) > 30000:
        raise ValueError('Invalid scale or document exceeds the PSD canvas limit.')

    def to_px(p):
        return [round((p[0]-left)*s, 5), round((top-p[1])*s, 5)]

    def portions(p):
        return p.sub_paths() if p.has_sub_paths else [p]

    def vertices(p, closed=False):
        points = []
        # Registered fills are enlarged again for the print sheet.
        tolerance = min(0.075/s, .002) if closed else 0.075/s
        for v in p.flattening(tolerance, segments=6 if closed else 4):
            pt = to_px(v)
            if not points or points[-1] != pt:
                points.append(pt)
        if closed and points and points[0] == points[-1]:
            points.pop()
        return points

    def intersects(points):
        xs, ys = zip(*points)
        return max(xs) >= 0 and min(xs) <= w and max(ys) >= 0 and min(ys) <= h

    def crop_save(im, filename, name):
        box = im.getbbox()
        if box is None:
            return None
        src = out / filename
        im.crop(box).save(src)
        return {'name':name, 'png':str(src), 'left':box[0], 'top':box[1]}

    objects, trees, line_objects, exclusions = [], [], [], collections.Counter()
    rules = cfg['geometry_layers']; stroke_styles = cfg['stroke_layers']
    activity_layers = {layer for layer, role in rules.items()
                       if role in ('paving', 'landscape') and activity_kind(layer)}
    play_labels = []
    scoped_trees = None
    tree_layers = calibration['tree_layers']
    if cfg.get('scope_to_frame') and tree_layers:
        scoped_trees = tree_scope(doc, cfg['frame_handles'], tree_layers, metric_scale(doc,cfg['units'])[0])
        if scoped_trees['duplicate_centers']:
            raise ValueError('Resolve duplicate CAD tree centers before rendering: '+str(scoped_trees['duplicate_centers'][:10]))
    allowed_trees = set(scoped_trees['handles']) if scoped_trees else None
    ink = tuple(bytes.fromhex(linework_color(cfg)))
    # Paint context and design strokes in separate buffers; do not infer fills from open lines.
    lines = {kind:Image.new('RGBA',(w,h)) for kind in ('context','design')}
    pens = {kind:ImageDraw.Draw(im) for kind,im in lines.items()}
    crown = Image.new('RGBA',(w,h)); library = args.mapping.parent / cfg['asset_library']
    catalog = {r['id']:r for r in json.loads((library/'assets.json').read_text('utf-8'))['assets']}
    tree_images = {}
    for key in cfg['tree_styles']:
        fn = library/catalog[key]['file']
        if file_hash(fn) != catalog[key]['png_sha256']:
            raise ValueError('Plant image hash differs from its catalog.')
        with Image.open(fn) as im:
            tree_images[key] = im.convert('RGBA')
    seen = collections.Counter()
    drawn_layers = collections.Counter()
    for e in drawing:
        layer = e.dxf.layer; typ = e.dxftype(); handle = e.dxf.handle
        seen[(layer,typ)] += 1
        group = rules.get(layer); style = stroke_styles.get(layer)
        if typ in ('TEXT', 'MTEXT') and not e.dxf.get('invisible', 0):
            label = e.plain_text().strip()
            state = doc.layers.get(layer) if layer in doc.layers else None
            if (state is not None and not state.is_off() and not state.is_frozen()
                    and not re.search('图例|legend', layer, re.I) and is_object_label(label) and play_surface(label)):
                play_labels.append((label, to_px(e.dxf.insert)))
        if not group and not style:
            continue
        visible = not (doc.layers.get(layer).is_off() or doc.layers.get(layer).is_frozen() or e.dxf.get('invisible',0))
        if not visible and group not in ('site','zones'):
            continue
        if typ == 'CIRCLE' and group == 'trees':
            if allowed_trees is not None and handle not in allowed_trees:
                continue
            if not e.dxf.extrusion.isclose((0,0,1)):
                exclusions['non_planar_plant_symbol'] += 1; continue
            ctr = to_px(e.dxf.center); radius = float(e.dxf.radius*s)
            if not (0 <= ctr[0] < w and 0 <= ctr[1] < h):
                continue
            idx = int(handle,16) % len(tree_images); key = cfg['tree_styles'][idx]
            size = max(1, round(2*radius)); im = tree_images[key].resize((size,size), Image.Resampling.LANCZOS)
            crown.alpha_composite(im, (round(ctr[0]-size/2), round(ctr[1]-size/2)))
            record={'handle':handle,'source_layer':layer,'center':ctr,'r':radius,'asset':key,'source_center':xy(e.dxf.center)}
            reviewed=(cfg.get('tree_inventory') or {}).get(handle,{})
            record.update({key:reviewed[key] for key in ('species','measured_crown_m','measurement_source') if key in reviewed})
            trees.append(record)
            continue
        if typ == 'HATCH' and group in ('paving','planting','landscape'):
            contours = []
            for boundary in e.paths.rendering_paths(e.dxf.hatch_style):
                p = path.from_hatch_boundary_path(boundary,e.ocs(),elevation=e.dxf.elevation.z)
                for part in portions(p):
                    pts = vertices(part,True)
                    if len(pts) < 3:
                        exclusions['degenerate_hatch_loop'] += 1; continue
                    contours.append(pts)
            if contours and intersects([p for ring in contours for p in ring]):
                name = e.dxf.pattern_name
                objects.append({'handle':handle,'source_layer':layer,'group':group,'pattern':name,
                                'color':cfg['colors'].get(name,cfg['colors'][group]),'loops':contours,
                                'source_hatch_style':e.dxf.hatch_style,'source_loop_count':len(e.paths)})
            continue
        if (typ in ('LWPOLYLINE','POLYLINE') and e.is_closed and (group in ('site','zones') or layer in activity_layers)
                or typ == 'CIRCLE' and layer in activity_layers and e.dxf.extrusion.isclose((0,0,1))):
            if group == 'site' and cfg.get('scope_to_frame') and handle not in calibration['frame_handles']:
                continue
            if group == 'site' and cfg.get('scope_to_frame'):
                pts = [to_px(point) for point in plan_boundary(e, min(.075 / s, .002))[0]]
            else:
                pts = vertices(path.make_path(e),True)
            if len(pts)>=3 and intersects(pts):
                objects.append({'handle':handle,'source_layer':layer,'group':group,'source_visible':visible,
                                'pattern':'','color':cfg['colors'][group],'loops':[pts]})
            continue
        if not style:
            continue
        if typ == 'INSERT':
            # These symbol layers use single-level blocks; record other geometry explicitly.
            if e.mcount > 1:
                entities = (v for insert in e.multi_insert() for v in insert.virtual_entities())
            else:
                entities = e.virtual_entities()
        else:
            entities = [e]
        displayed = False
        for item in entities:
            if item.dxftype() not in ('LWPOLYLINE','POLYLINE','LINE','ARC','ELLIPSE','CIRCLE','SPLINE'):
                exclusions[layer+'/'+item.dxftype()] += 1; continue
            p = path.make_path(item)
            for part in portions(p):
                pts = vertices(part)
                if len(pts)>=2 and intersects(pts):
                    pens[style['group']].line([tuple(p) for p in pts],fill=(*ink,style['rgba'][3]),width=style['width'])
                    displayed = True
        if displayed:
            drawn_layers[layer] += 1
            line_objects.append({'handle':handle,'source_layer':layer,'type':typ})
    plates = [crop_save(lines['context'],'context.png','测绘参照线'),crop_save(lines['design'],'design.png','CAD 铺装、园路与设施线'),crop_save(crown,'plants.png','冠形表现 · 原 CAD 圆心')]
    if play_labels:
        bind_play_labels(objects, play_labels)
    controls = []
    for handle in cfg['dimension_handles']:
        dim = doc.entitydb[handle]
        a,b = xy(dim.dxf.defpoint2),xy(dim.dxf.defpoint3); length = math.dist(a,b)
        controls.append({'handle':handle,'endpoints':[a,b],'pixels':[to_px(a),to_px(b)],'measured':length,'dimension':dim.dxf.actual_measurement})
    job = {'size':[w,h],'dpi':cfg['dpi'],'source_dxf_sha256':file_hash(args.dxf),'source_dwg_sha256':cfg.get('source_dwg_sha256'),
           'cad_to_pixel':[[s,0,-s*left],[0,-s,s*top]],'pixel_to_cad':[[1/s,0,left],[0,-1/s,top]],
           'units':cfg['units'],'units_note':dwg_note,'units_note_handle':cfg.get('units_note_handle'),'frame_handles':cfg['frame_handles'],
           'dimension_checks':controls,'objects':objects,'trees':trees,'plates':plates,'line_sources':line_objects,
           'output':str(out/'景观彩平.psd'),'preview':str(out/'彩平预览.png'), 'overlay':str(out/'CAD叠加.png'),
           'groups':{'site':'项目范围 · 中性底色','paving':'铺装 · CAD 填充','planting':'种植池 · CAD 填充','landscape':'景观 · CAD 填充','zones':'分区 · 原图关闭','trees':'植物定位 · CAD 符号'},
           'native_control_name':'CAD_tree_centers','curve_flattening_px':0.075}
    if scoped_trees:
        job['mapped_tree_scope'] = scoped_trees
    if cfg.get('north_arrow') is not None and cfg['north_arrow'] is not False:
        direction(cfg['north_arrow'], job['cad_to_pixel'])
        job['north_arrow'] = cfg['north_arrow']
    if calibration['scope_to_frame']:
        job['scope_to_frame'] = True
        job['frame_areas_m2'] = calibration['frame_areas_m2']
    scale=metric_scale(doc,cfg['units'])[0]
    for layer,levels in drawing_mounds(doc,scale,cfg['frame_handles'] if calibration['scope_to_frame'] else []):
        record=mound_record(layer,levels)
        for contour,level in zip(record['contours'],levels,strict=True):
            contour['ring_px']=[to_px((east/scale,north/scale)) for east,north in level['shape'].exterior.coords]
        if all(0<=east<w and 0<=north<h for east,north in record['contours'][0]['ring_px']):
            job.setdefault('grass_mounds',[]).append(record)
    if cfg.get('canopy_design'):
        design=cfg['canopy_design']
        job['canopy_design']=json.loads((args.mapping.parent/design).read_text('utf-8-sig')) if isinstance(design,str) else design
    if set(cfg.get('tree_inventory',{}))-{tree['handle'] for tree in trees}:
        raise ValueError('A mapped species or measured crown does not match a registered CAD stem')
    if not all(plates) or not objects:
        raise ValueError('Empty required rendering layer; check mapping and extent.')
    write_json(out/'plan-job.json',job)
    write_json(out/'inventory.json',{'dxf_version':doc.dxfversion,'insunits':doc.units,'model_entities':sum(seen.values()),'layers':len(doc.layers),
        'model_type_counts':dict(collections.Counter(e.dxftype() for e in drawing)),'source_layer_counts':{l:dict((t,n) for (k,t),n in seen.items() if k==l) for l,_ in seen},
        'block_definitions':len(doc.blocks),'xrefs':[b.name for b in doc.blocks if b.block.dxf.flags & 12],'layouts':doc.layout_names(),
        'frame_only':True,'painted_line_objects':dict(drawn_layers),'unrendered_on_mapped_layers':dict(exclusions),
        'scope':'Reviewed landscape layers within frame. CAD prototype, survey and utility content outside the mapped layers remains in source DXF.'})
    print(w,h,collections.Counter(x['group'] for x in objects),'plant symbols',len(trees),'line objects',len(line_objects))


if __name__ == '__main__':
    main()

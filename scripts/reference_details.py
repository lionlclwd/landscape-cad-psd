"""Draw editable, site-registered detail for a reviewed presentation reference."""
import hashlib
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps
from psd_tools import PSDImage
from shapely import line_merge, set_precision
from shapely.geometry import LineString, Point, box as rectangle
from shapely.ops import polygonize, unary_union

from crown_sources import read_source_layers
from landscape_elements import GROUND_OBSTACLES
from planting_design import ring_shape
from site_details import line_parts
from site_light import byte_plane, mask_for
from trained_plan_assets import bbox, file_hash, layer_record, read, texture_window


GROUPS = dict(plant_detail='种植细部 · 林下与地被', edging='材料交界 · 岸线与石材',
              furniture='硬景细部 · 坐具与设施', figures='活动配景 · 俯视人物')
WALK_OBSTACLES = ('parking', 'landscape', 'planting', 'extra', 'court_base', 'hardscape_paving',
                  'walls', 'wall_tops', 'rocks', 'planter_rims', *GROUND_OBSTACLES)
BED_OBSTACLES = ('parking', 'paving', 'court_base', 'planter_rims', 'hardscape_paving', 'walls', 'wall_tops', 'rocks', *GROUND_OBSTACLES)


def field_box(obj, frame):
    x,y,r,b=bbox(obj['loops'])
    return max(x,frame[0]),max(y,frame[1]),min(r,frame[2]),min(b,frame[3])


def stamped_foliage(obj, mask, box, ppm, sources, out, treatment=None):
    """Group real herbaceous cutouts into patches inside an already designated planting bed."""
    key=obj['name'].split()[0]
    rng=np.random.default_rng(int.from_bytes(hashlib.sha256(key.encode()).digest()[:4],'big'))
    ys,xs=np.nonzero(np.asarray(mask))
    pockets=max(1,round(len(xs)/(ppm**2*19)))
    leaves=Image.new('RGBA',mask.size)
    treatment=treatment or {}
    per_pocket=treatment.get('leaves_per_pocket',[7,16])
    width_m=treatment.get('width_m',[1.0,2.35])
    visible_pockets=0

    @lru_cache(maxsize=160)
    def motif(index,width,angle):
        source=sources[index]
        resized=source.resize((width,max(1,round(width*source.height/source.width))),Image.Resampling.LANCZOS)
        return resized.rotate(angle,Image.Resampling.BICUBIC,expand=True)

    for sample in rng.integers(0,len(xs),size=pockets):
        spread=rng.uniform(.7,1.85)*ppm
        direction=int(rng.integers(12))
        placed=False
        for dx,dy in rng.normal(size=(int(rng.integers(per_pocket[0],per_pocket[1]+1)),2)):
            cx,cy=round(xs[sample]+dx*spread),round(ys[sample]+dy*spread*.74)
            if not (0<=cx<mask.width and 0<=cy<mask.height and mask.getpixel((cx,cy))):
                continue
            index=int(rng.integers(len(sources)))
            width=max(3,round(rng.uniform(*width_m)*ppm))
            angle=(direction+int(rng.integers(-2,3)))%12*30
            stamp=motif(index,width,angle)
            leaves.alpha_composite(stamp,(cx-stamp.width//2,cy-stamp.height//2))
            placed=True
        visible_pockets+=int(placed)
    shade=Image.new('RGBA',mask.size,'#34422D')
    offset=Image.new('L',mask.size)
    offset.paste(leaves.getchannel('A'),(-max(1,round(.12*ppm)),max(1,round(.17*ppm))))
    shade.putalpha(offset.filter(ImageFilter.GaussianBlur(.65)).point(lambda v:round(v*.49)))
    shade.alpha_composite(leaves)
    shade.putalpha(ImageChops.multiply(shade.getchannel('A'),mask))
    if not shade.getbbox():
        return None
    row=layer_record(shade,box,out/f'herb-{key}.png',key+' 地被叶簇 · 既有种植面')
    row.update(surface=obj['name'],effect='herbaceous',pockets=visible_pockets,layer_opacity=treatment.get('opacity',178))
    return row


def grass_dapple(obj, mask, box, trees, grain, origin, cast, ppm, out):
    """Let actual neighbouring crowns determine where the substrate shows broken light."""
    left,top,right,bottom=box
    strength=np.zeros((mask.height,mask.width),np.float32)
    touched=[]
    for tree in trees:
        radius=tree['r']
        cx=tree['center'][0]+cast[0]*radius
        cy=tree['center'][1]+cast[1]*radius
        reach=radius*3
        l,t=max(left,math.floor(cx-reach)),max(top,math.floor(cy-reach))
        r,b=min(right,math.ceil(cx+reach)),min(bottom,math.ceil(cy+reach))
        if l>=r or t>=b or not mask.crop((l-left,t-top,r-left,b-top)).getbbox():
            continue
        gy,gx=np.ogrid[t:b,l:r]
        u=(gx-cx)/radius
        v=(gy-cy)/radius
        weight=np.clip(np.exp(-.60*(u*u+1.15*v*v+.4*u*v))-.012,0,1)
        patch=strength[t-top:b-top,l-left:r-left]
        np.maximum(patch,weight,out=patch)
        touched.append(tree['handle'])
    if not touched:
        return None
    width=max(5,round(12*ppm))
    tile=grain.resize((width,max(2,round(width*grain.height/grain.width))),Image.Resampling.LANCZOS)
    p10,p90=np.percentile(np.asarray(tile),[10,90])
    tones=np.clip((np.asarray(texture_window(tile,box,origin),np.float32)-p10)/max(1,p90-p10),0,1)
    dark=Image.new('RGBA',mask.size,'#314D39')
    dark.putalpha(byte_plane(strength*(37+82*(1-tones))))
    light=Image.new('RGBA',mask.size,'#E8E1A8')
    light.putalpha(byte_plane(strength*np.maximum(tones-.48,0)*83))
    dark.alpha_composite(light)
    dark.putalpha(ImageChops.multiply(dark.getchannel('A'),mask))
    if not dark.getbbox():
        return None
    key=obj['name'].split()[0]
    row=layer_record(dark,box,out/f'dapple-{key}.png',key+' 林下斑驳 · 原树位投光')
    row.update(surface=obj['name'],effect='dapple',tree_handles=touched)
    return row


def furniture_plate(paths, handle, name, kind, ppm, cast, out):
    """Recover enclosed facets from projected linework; keep the open space between arms."""
    aa=4
    x,y,r,b=bbox(paths)
    pad=math.ceil(1.5*ppm)
    x,y,r,b=x-pad,y-pad,r+pad,b+pad
    paper=Image.new('RGBA',((r-x)*aa,(b-y)*aa))
    def local(points):
        return [((u-x)*aa,(v-y)*aa) for u,v in points]
    pen=ImageDraw.Draw(paper)
    lines=[LineString(path) for path in paths if len(path)>=2 and (path[0]!=path[-1] or len(path)>3)]
    faces=polygonize(unary_union(set_precision(lines,.015)))
    bench=kind=='bench'
    colors=('#A78D6F','#B5A18A','#96816D','#C4B59D') if bench else ('#B4ABA0','#C7B9A3','#968E83','#D0C7B6')
    retained=0
    for face in faces:
        area=face.area/ppm**2
        if not .004<=area<=(.32 if bench else 1.05):
            continue
        pts=local(face.exterior.coords)
        pen.polygon(pts,fill=colors[retained%len(colors)])
        for hole in face.interiors:
            pen.polygon(local(hole.coords),fill=(0,0,0,0))
        retained+=1
    if not retained:
        raise ValueError('No closed finish faces in CAD fixture '+handle)
    stroke=max(1,round(aa*ppm*(.046 if bench else .065)))
    for path in paths:
        pen.line(local(path),fill='#6A6359' if bench else '#696A64',width=stroke)
    ink=paper.resize((r-x,b-y),Image.Resampling.LANCZOS)
    alpha=ink.getchannel('A')
    shadow=Image.new('RGBA',ink.size,'#43473F')
    offset=Image.new('L',ink.size)
    length=(.46 if bench else 1.22)*ppm
    norm=math.hypot(*cast) or 1
    offset.paste(alpha,(round(length*cast[0]/norm),round(length*cast[1]/norm)))
    shadow.putalpha(offset.filter(ImageFilter.GaussianBlur(.65 if bench else 1.05)).point(lambda v:round(v*.50)))
    shadow.alpha_composite(ink)
    row=layer_record(shadow,(x,y,r,b),out/f'fixture-{handle}.png',handle+' '+name+' · 表现色')
    row.update(effect='fixture',handle=handle,kind=kind,facets=retained)
    return row


def walk_barriers(obj, geom):
    """Account for a higher piece of paving over a field, and for holes and built objects."""
    paving = geom.get('paving', [])
    above = next((i+1 for i, item in enumerate(paving) if item['name'] == obj['name']), 0)
    return paving[above:] + [item for group in WALK_OBSTACLES for item in geom.get(group, [])]


def stone_edge(obj, barriers, frame, ppm, out):
    if obj['name'].split()[1:] != ['_USER']:
        raise ValueError('Illustrated edging needs a presentation paving face: '+obj['name'])
    box = field_box(obj, frame)
    x, y, right, bottom = box
    aa = 3
    size = right-x, bottom-y
    plate = Image.new('RGBA', (size[0]*aa, size[1]*aa))
    draw = ImageDraw.Draw(plate)
    width = .52*ppm
    def local(coords):
        return [((u-x)*aa, (v-y)*aa) for u, v in coords]
    face = ring_shape(obj['loops'])
    colors = [(203,200,186,213), (191,190,178,220), (211,207,194,220), (199,197,186,214)]
    for points in line_parts(face.boundary):
        edge = LineString(points)
        count = max(1, round(edge.length/(.94*ppm)))
        interval = edge.length/count
        draw.line(local(points), fill=colors[0], width=max(1,round(2*width*aa)), joint='curve')
        for i in range(count):
            p = edge.interpolate(i*interval)
            q = edge.interpolate((i+.04)*interval)
            length = p.distance(q)
            if length < 1e-6:
                continue
            nx, ny = -(q.y-p.y)/length*width, (q.x-p.x)/length*width
            middle = edge.interpolate((i+.5)*interval)
            draw.line(local([(middle.x-nx,middle.y-ny),(middle.x+nx,middle.y+ny)]),
                      fill=colors[(i*7+i//3)%len(colors)], width=max(1,round(.75*interval*aa)))
            draw.line(local([(p.x-nx,p.y-ny),(p.x+nx,p.y+ny)]),
                      fill=(106,109,103,208), width=max(1,round(.071*ppm*aa)))
    for line in line_parts(face.buffer(-width).boundary):
        draw.line(local(line), fill=(117,121,113,185), width=max(1,round(.074*ppm*aa)))
    plate = plate.resize(size, Image.Resampling.LANCZOS)
    plate.putalpha(ImageChops.multiply(plate.getchannel('A'), mask_for([obj], barriers, box)))
    key = obj['name'].split()[0]
    row = layer_record(plate, box, out/f'edge-{key}.png', key+' 弧边石带 · 分缝示意')
    return dict(row, effect='stone_edge', surface=obj['name'], width_m=width/ppm)


def bank_wash(obj, land_objects, frame, ppm, out):
    """Use the land outline to find the bank; clipped water also has artificial outer edges."""
    land = unary_union([ring_shape(item['loops']) for item in land_objects])
    water = ring_shape(obj['loops'])
    shore = land.boundary.intersection(water.buffer(.5*ppm)).intersection(rectangle(*frame).buffer(-4*ppm))
    lines = [LineString(p) for p in line_parts(line_merge(shore)) if LineString(p).length > 4*ppm]
    if not lines:
        return None
    box = field_box(obj, frame)
    x, y, r, b = box
    legal = mask_for([obj], land_objects, box)
    size = r-x, b-y
    washes = Image.new('RGBA', size)
    for radius, color, opacity in ((2.75,'#ABC2B4',63), (1.28,'#B4C9B9',68), (.27,'#516E70',83)):
        alpha = Image.new('L', size)
        pen = ImageDraw.Draw(alpha)
        for line in lines:
            pen.line([(u-x,v-y) for u,v in line.coords], fill=opacity,
                     width=max(1,round(2*radius*ppm)), joint='curve')
        wash = Image.new('RGBA', size, color)
        wash.putalpha(alpha.filter(ImageFilter.GaussianBlur(max(.7, radius*ppm*.25))))
        washes.alpha_composite(wash)
    key = obj['name'].split()[0]
    rng = np.random.default_rng(int.from_bytes(hashlib.sha256(key.encode()).digest()[:4],'big'))
    pen = ImageDraw.Draw(washes)
    for line in lines:
        distance = rng.uniform(2,5)*ppm
        while distance < line.length-ppm:
            center = line.interpolate(distance)
            tangent = line.interpolate(distance+.35*ppm)
            angle = math.atan2(tangent.y-center.y, tangent.x-center.x)
            tx, ty = math.cos(angle), math.sin(angle)
            for _ in range(int(rng.integers(9,24))):
                along, across = rng.normal(0,1.55)*ppm, rng.uniform(-2.05,2.05)*ppm
                u, v = center.x+tx*along-ty*across-x, center.y+ty*along+tx*across-y
                length = rng.uniform(.08,.44)*ppm
                pen.line([(u,v),(u+length*tx,v+length*ty)], fill=(226,236,221,int(rng.integers(66,144))),
                         width=max(1,round(.075*ppm)))
            distance += rng.uniform(5,14)*ppm
    washes.putalpha(ImageChops.multiply(washes.getchannel('A'), legal))
    if not washes.getbbox():
        return None
    row = layer_record(washes, box, out/f'shore-{key}.png', key+' 临岸浅水与碎光 · 示意')
    return dict(row, effect='bank', surface=obj['name'], shore_length_m=round(sum(l.length for l in lines)/ppm,2))


def figure_cutouts(path, spec):
    if file_hash(path) != spec['source_sha256']:
        raise ValueError('Figure source PSD changed: '+str(path))
    psd = PSDImage.open(path)
    layer = next(layer for layer in psd.descendants() if layer.layer_id == spec['layer_id'])
    if (layer.kind != 'pixel' or layer.blend_mode.value != b'norm' or layer.fill_opacity != 255
            or layer.has_mask() or layer.has_vector_mask() or layer.clipping or layer.has_effects()):
        raise ValueError('Review compositing on the selected figure layer')
    parent = layer.parent
    while parent is not psd:
        if (parent.opacity != 255 or parent.blend_mode.value not in (b'pass',b'norm') or parent.has_mask()
                or parent.has_vector_mask() or parent.has_effects() or parent.clipping):
            raise ValueError('Review compositing on the figure parent group')
        parent = parent.parent
    pixels = layer.topil(apply_icc=False).convert('RGBA')
    art = {}
    for key, box in spec['crops'].items():
        l,t,r,b = box
        if not (layer.left <= l < r <= layer.right and layer.top <= t < b <= layer.bottom):
            raise ValueError('Figure crop outside the source layer: '+key)
        art[key] = pixels.crop((l-layer.left,t-layer.top,r-layer.left,b-layer.top))
        if not art[key].getbbox():
            raise ValueError('Empty figure crop: '+key)
    return art, int(layer.opacity)


def figure_stamp(cutout, extent_px, turn):
    stamp = cutout.rotate(turn, Image.Resampling.BICUBIC, expand=True)
    stamp = stamp.crop(stamp.getchannel('A').getbbox())
    scale = extent_px/max(stamp.size)
    return stamp.resize(tuple(max(1,round(v*scale)) for v in stamp.size), Image.Resampling.LANCZOS)


def place_figures(spec, root, cfg, geom, trees, fixtures, out):
    path = root/spec['file']
    art, opacity = figure_cutouts(path, spec)
    ppm = cfg['dpi']/25.4*1000/cfg['scale']
    factor = ppm/cfg['source_px_per_m']
    frame = rectangle(*cfg['map_frame'])
    objects = {o['name'].split()[0]:o for k in ('fields','paving') for o in geom.get(k,[])}
    obstacles = [Point(tree['center']).buffer(tree['r']) for tree in trees]
    for fixture in fixtures:
        with Image.open(fixture['file']) as plate:
            x, y = fixture['left'], fixture['top']
            obstacles.append(rectangle(x, y, x+plate.width, y+plate.height))
    rows = []
    for index, (key, point, crop, extent, turn) in enumerate(spec['placements'], 1):
        obj = objects[key]
        stamp = figure_stamp(art[crop], extent*ppm, turn)
        cx, cy = [v*factor+o for v,o in zip(point,cfg['map_offset'])]
        x, y = round(cx-stamp.width/2), round(cy-stamp.height/2)
        box = (x,y,x+stamp.width,y+stamp.height)
        bounds = rectangle(*box)
        legal = mask_for([obj], walk_barriers(obj,geom), box)
        if (not frame.covers(bounds) or any(obstacle.intersects(bounds) for obstacle in obstacles)
                or ImageChops.subtract(stamp.getchannel('A'), legal).getbbox()):
            raise ValueError('Figure collides with a mapped object or crosses its walking surface: '+key)
        obstacles.append(bounds)
        row = layer_record(stamp, box, out/f'figure-{index}.png', f'{index:02d} {key} · {crop}')
        rows.append(dict(row, effect='figure', surface=obj['name'], source_xy=point, crop=crop,
                         extent_m=extent, turn=turn, layer_opacity=opacity))
    source = dict(source=str(path),source_sha256=spec['source_sha256'],layer_id=spec['layer_id'],
                  crops=spec['crops'],opacity=opacity)
    return rows, source


def build_details(cfg,geom,tree_rows,domains,site,traces,library,brief,out):
    spec=cfg['presentation']['reference_details']
    ppm=cfg['dpi']/25.4*1000/cfg['scale']
    frame=cfg['map_frame']
    root=(brief.parent/cfg['training']['library_root']).resolve()
    cast=cfg['training'].get('shadow_preset',{}).get('cast_offset_ratio',[-.4,.6])
    result={key:[] for key in GROUPS}
    index={o['name'].split()[0]:o for group in ('fields','extra','planting') for o in geom.get(group,[])}
    hard=[o for k in BED_OBSTACLES for o in geom.get(k,[])]
    sources={}
    if spec.get('planting_faces'):
        plants=root/'分析成果/植物素材'
        if library.get('understory'):
            selected=[library['understory'][key] for key in spec['herb_assets']]
        else:
            rows={r['id']:r for r in read(plants/'assets.json')['assets']}
            selected=[dict(rows[k],file=str(plants/rows[k]['file'])) for k in spec['herb_assets']]
        for board,digest in {(row['source'],row['source_sha256']) for row in selected}:
            if file_hash(board)!=digest:
                raise ValueError('Changed herbaceous source board '+str(board))
        opacities=read_source_layers(selected,check_pixels=True)
        art=[]
        for row in selected:
            if file_hash(row['file'])!=row['png_sha256'] or row.get('visual_style')!='herbaceous_or_aquatic_non_tree':
                raise ValueError('Expected a reviewed herbaceous cutout '+row['id'])
            with Image.open(row['file']) as image:
                tile=image.convert('RGBA')
            tile.putalpha(tile.getchannel('A').point(lambda v:round(v*opacities[row['id']]/255)))
            art.append(tile)
            sources[row['id']]={key:row[key] for key in ('id','source','source_kind','source_sha256','file','png_sha256','size_px','bbox_px','layer_index','layer_path') if key in row}
        for key in spec['planting_faces']:
            obj=index[key]
            box=field_box(obj,frame)
            if box[0]>=box[2] or box[1]>=box[3]:
                continue
            mask=mask_for([obj],hard,box)
            if mask.getbbox():
                result['plant_detail'].append(stamped_foliage(obj,mask,box,ppm,art,out,spec.get('herb_treatment')))
    if spec.get('dapple_lawns'):
        turf,barriers=domains['lawn']
        lawns={row['name'].split()[0]:row for row in turf}
        mat=library['materials'][spec['leaf_texture']]
        with Image.open(mat['path']) as source:
            grain=ImageOps.grayscale(source)
        for key in spec['dapple_lawns']:
            obj=lawns[key]
            box=field_box(obj,frame)
            if box[0]>=box[2] or box[1]>=box[3]:
                continue
            mask=mask_for([obj],barriers,box)
            row=grass_dapple(obj,mask,box,tree_rows,grain,cfg['map_offset'],cast,ppm,out)
            if row and 'dapple_opacity' in spec:
                row['layer_opacity']=spec['dapple_opacity']
            result['plant_detail'].append(row)
        sources[mat['id']]=dict(source=mat['path'],sha256=mat['sha256'])
    for name,kind in spec.get('fixtures',{}).items():
        line=next(r for r in site['linework'] if r['name']==name and r['block'])
        for handle,(_,_,paths) in zip(line['handles'],traces[name],strict=True):
            item=furniture_plate(paths,handle,name,kind,ppm,cast,out)
            item['block']=line['block']
            result['furniture'].append(item)
    for obj in geom.get('paving',[]):
        if obj['name'].split()[0] in spec.get('stone_edges',[]):
            result['edging'].append(stone_edge(obj,walk_barriers(obj,geom),frame,ppm,out))
    for obj in geom.get('water_context',[]):
        if obj['name'].split()[0] in spec.get('banks',[]):
            result['edging'].append(bank_wash(obj,geom['site'],frame,ppm,out))
    if spec.get('figures'):
        result['figures'],sources['figures']=place_figures(spec['figures'],root,cfg,geom,tree_rows,result['furniture'],out)
    return {key:[row for row in rows if row] for key,rows in result.items()},sources

"""Register a continuous turf texture and selective detail layers to the same CAD grid."""
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps

from site_light import byte_plane, focus_weight, mask_for
from trained_plan_assets import bbox, file_hash, read, texture_window


GROUP_NAME='草坪肌理 · 叠加'
BASE_GROUP='草坪底纹 · 全场连续'


def lawn_grid(cfg):
    spec = cfg['presentation']['lawn_overlay']
    ppm = cfg['dpi'] / 25.4 * 1000 / cfg['scale']
    width_m = float(spec.get('tile_width_m', 44))
    if not math.isfinite(width_m) or width_m <= 0:
        raise ValueError('Expected a positive lawn tile_width_m')
    ax, ay = spec.get('anchor_cad_m', (0, 0))
    tx, ty = cfg['source_origin_px']
    ox, oy = cfg['map_offset']
    factor = ppm / cfg['source_px_per_m']
    origin = [round(ox + tx*factor + ax*ppm), round(oy + ty*factor - ay*ppm)]
    return dict(anchor_cad_m=[ax, ay], origin_px=origin, width_m=width_m, width_px=max(1, round(width_m*ppm)))


def lawn_tile(path, width):
    with Image.open(path) as original:
        rgb = ImageOps.exif_transpose(original).convert('RGB')
        return rgb.resize((width, max(1, round(width*rgb.height/rgb.width))), Image.Resampling.LANCZOS)


def prepare_lawn_layers(cfg, domains, center, radius, brief, out):
    beds, exclude = domains['lawn']
    frame = cfg['map_frame']
    full_mask = mask_for(beds, exclude, frame)
    visible = full_mask.getbbox()
    if visible is None:
        return None, []
    spec=cfg['presentation']['lawn_overlay']
    catalog=read(Path(brief).parent/spec['catalog'])
    profile = cfg['training']['profile'] if cfg['presentation'].get('named_style') else None
    selection = catalog['profiles'].get(profile, catalog['reference'])
    base_id = selection[1] if profile in catalog['profiles'] else catalog.get('reference_base', selection[1])
    grid = lawn_grid(cfg)
    root=(Path(brief).parent/cfg['training']['library_root']/catalog['directory']).resolve()
    sources={}
    for key in dict.fromkeys([base_id, *selection]):
        row=catalog['materials'][key]
        path=root/row['file']
        if file_hash(path)!=row['sha256']:
            raise ValueError('Lawn texture changed: '+str(path))
        sources[key]=(path, lawn_tile(path, grid['width_px']))
    composition=cfg['presentation'].get('focus',{})
    primary=set(composition.get('primary_beds',[]))
    backdrop=set(composition.get('backdrop_beds',[]))
    secondary=cfg['presentation'].get('secondary_center')
    medium=cfg.get('paint',{}).get('medium',cfg['presentation'].get('medium'))
    gain={'flat_vector_clean':.48,'minimalist_matte_paper':.70,'nightscape_luminous':.65}.get(medium,1.)
    def make_layer(source_id, mask, left, top, stem, name, opacity):
        path, tile = sources[source_id]
        image_file = out/f'{stem}.png'
        mask_file = out/f'{stem}-mask.png'
        crop = texture_window(tile, (left, top, left+mask.width, top+mask.height), grid['origin_px'])
        crop.save(image_file, compress_level=1)
        mask.save(mask_file, compress_level=1)
        return dict(name=f'{name} · {path.stem}', left=left, top=top, file=str(image_file), mask_file=str(mask_file),
                    blend_mode='overlay', layer_opacity=round(255*gain*opacity), texture_grid=grid,
                    texture_source=str(path), texture_sha256=catalog['materials'][source_id]['sha256'])

    base = make_layer(base_id, full_mask.crop(visible), frame[0]+visible[0], frame[1]+visible[1],
                      'lawn-base', '连续草坪底纹', .28)
    layers=[]
    for bed in beds:
        key=bed['name'].split()[0]
        l,t,r,b=bbox(bed['loops'])
        l,t,r,b=max(frame[0],l),max(frame[1],t),min(frame[2],r),min(frame[3],b)
        if l>=r or t>=b:
            continue
        hard=mask_for([bed],exclude,(l,t,r,b))
        small=(max(3,round((r-l)/6)),max(3,round((b-t)/6)))
        gx=l+(np.arange(small[0])[None,:]+.5)*(r-l)/small[0]
        gy=t+(np.arange(small[1])[:,None]+.5)*(b-t)/small[1]
        focus=(focus_weight(gx,gy,center,radius) if center is not None else
               np.full((small[1],small[0]),float(key in primary)))
        support=focus_weight(gx,gy,secondary,radius*.55) if secondary else 0.
        weight=np.clip((np.maximum(focus,.49*support)-.18)/.60,0,1)
        if key in primary:
            # Leave an open centre. The extra grain is most legible where the lawn meets the plaza.
            edge=1-np.asarray(hard.resize(small).filter(ImageFilter.GaussianBlur(max(1,radius/72))),np.float32)/255.
            weight*=.52+.48*np.clip(edge*2,0,1)
        mask=ImageChops.multiply(hard,byte_plane(255*weight).resize(hard.size,Image.Resampling.BICUBIC))
        if mask.getextrema()[1]<8:
            continue
        main=key not in backdrop and (key in primary or (center is not None and focus.max()>.8 and np.mean(focus)>.48))
        source_id=selection[0 if main else 1]
        layer = make_layer(source_id, mask, l, t, f'lawn-{key}', bed['name'], .26 if main else .14)
        layer['bed'] = bed['name']
        layers.append(layer)
    return base, layers


def overlay_crop(canvas, texture, mask, opacity, xy):
    """Apply the same Overlay math when rendering the two magnified insets."""
    x,y=xy;w,h=texture.size
    base=canvas.crop((x,y,x+w,y+h)).convert('RGB')
    result=ImageChops.overlay(base,texture.convert('RGB'))
    alpha=mask.point(lambda a:(a*opacity+127)//255)
    canvas.paste(result,xy,alpha)

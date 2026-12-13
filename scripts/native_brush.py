"""Paint registered strokes in Photoshop, then separate the native tonal edits for the print stack."""
import hashlib
import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter
from psd_tools import PSDImage

from cache_io import cached_result
from site_light import byte_plane, contour_slopes, focus_weight, mask_for
from trained_plan_assets import file_hash, layer_record, texture_window


SCRIPTS=Path(__file__).resolve().parent
SOFT=['柔边圆','Soft Round']
CHARCOAL=['KYLE 终极炭笔 25 像素中等 2',"KYLE Ultimate Charcoal Pencil 25px Med2"]
SPATTER=['Kyle 的喷溅画笔 - 高级喷溅和纹理',"Kyle's Spatter Brushes - Supreme Spatter & Texture"]


def brush_paths(domains, frame, contours, center, radius, ppm, direction, secondary=None, water_swatch=False):
    x,y,r,b=frame
    size=(r-x,b-y)
    small=(max(3,round(size[0]/8)),max(3,round(size[1]/8)))
    sx,sy=small[0]/size[0],small[1]/size[1]
    masks={k:mask_for(*v,frame) for k,v in domains.items() if v[0]}
    low={k:np.asarray(m.resize(small,Image.Resampling.BILINEAR))>128 for k,m in masks.items()}
    gx=x+(np.arange(small[0])[None,:]+.5)/sx
    gy=y+(np.arange(small[1])[:,None]+.5)/sy
    primary=focus_weight(gx,gy,center,radius) if center else np.ones((small[1],small[0]))
    supporting=focus_weight(gx,gy,secondary,radius*.51) if secondary else 0.
    rng=np.random.default_rng(74631)
    paths=[]; passes=[]

    def strokes(area, spacing, length, direction_angle=None):
        yy,xx=np.nonzero(area)
        count=max(1,round(len(xx)/(sx*sy*(spacing*ppm)**2)))
        if not len(xx):
            return []
        indices=rng.integers(len(xx),size=count)
        result=[]
        for i in indices:
            xx0=(xx[i]+rng.random())/sx
            yy0=(yy[i]+rng.random())/sy
            angle=rng.uniform(-math.pi,math.pi) if direction_angle is None else direction_angle+rng.normal(0,.34)
            reach=rng.uniform(.44,1.18)*length*ppm
            dx=reach*math.cos(angle);dy=reach*math.sin(angle)
            result.append([[round(xx0-dx*.5,2),round(yy0-dy*.5,2)],[round(xx0+dx*.5,2),round(yy0+dy*.5,2)]])
        return result

    def add(name,layer,points,brush,diameter,**options):
        if not points:
            return
        paths.append(dict(name=name,lines=points))
        passes.append(dict(path=name,layer=layer,brush=brush,diameter=round(ppm*diameter,2),
                           soft=brush==SOFT,tool=options.pop('tool','paintbrushTool'),**options))

    if 'lawn' in low and low['lawn'].any():
        grass=low['lawn']
        blur=np.asarray(Image.fromarray(grass).convert('L').filter(ImageFilter.GaussianBlur(4.5*ppm*sx)))/255
        edge=np.clip(2*(1-blur),0,1)
        # Concentrate detail at the primary transition; leave the middle of the lawn and peripheral beds calm.
        fringe=grass & ((primary*(.18+.82*edge)>.235) | (supporting*(.07+.5*edge)>.255))
        if not fringe.any():
            fringe=grass & (primary>=np.percentile(primary[grass],85))
        add('grass-wash','Grass',strokes(fringe,12,9),SOFT,13,base=128,opacity=10,gray=107)
        add('grass-grain','Grass',strokes(fringe,2.1,2.9),CHARCOAL,2.1,opacity=56,gray=61)
        add('grass-leaf','Grass',strokes(fringe,2.3,2.4),CHARCOAL,2.1,opacity=48,gray=186)
        if contours:
            ridges=Image.new('L',small); pen=ImageDraw.Draw(ridges)
            for line in contours:
                pen.line([((u-x)*sx,(v-y)*sy) for u,v in line],fill=255,width=max(1,round(ppm*sx)))
            slopes=contour_slopes(ridges,contours,(x,y),(sx,sy),ppm,direction)
            for bright,layer,tool,mode,exposure in ((True,'Dodge','dodgeTool','dodgeM',10),
                                                    (False,'Burn','burnInTool','burnInM',9)):
                signal=slopes if bright else -slopes
                positive=signal[grass & (signal>0.012)]
                if positive.size:
                    selected=grass & (primary+.43*supporting>.29) & (signal>=max(.018,np.percentile(positive,57)))
                    add('slope-'+layer,layer,strokes(selected,6,5.8),SOFT,10.5,copy='Grass',
                        tool=tool,range=mode,exposure=exposure)
    if 'water' in low and low['water'].any():
        wet=low['water']
        foreground=wet & (primary>=np.percentile(primary[wet],54))
        add('water-depth','Water',strokes(wet,9.5,6),SOFT,11,base=128,opacity=30,gray=67)
        add('water-mist','Water',strokes(foreground,5.5,3.4),SOFT,7.5,opacity=27,gray=192)
        add('water-grain','Water',strokes(wet,2.3,.8,.25),CHARCOAL,2.1,opacity=39,gray=65)
        add('water-grain-light','Water',strokes(foreground,2.1,.9,.25),CHARCOAL,2.1,opacity=33,gray=194)
        if water_swatch and min(size)>=96:
            # The sampled tip keeps its native 284 px diameter. Paint the swatch before scaling it.
            sw,sh=min(512,size[0]),min(384,size[1])
            pigment=np.random.default_rng(5189)
            for label,spacing,options in [('dark',3600,dict(base=128,opacity=48,gray=43)),
                                          ('light',4300,dict(opacity=40,gray=210))]:
                points=pigment.uniform([0,0],[sw,sh],size=(max(3,round(sw*sh/spacing)),2))
                marks=[[[round(u,2),round(v,2)],[round(u+5,2),round(v+2,2)]] for u,v in points]
                add('water-paper-'+label,'WaterGrain',marks,SPATTER,1,**options)
        shore=np.asarray(Image.fromarray(wet).convert('L').filter(ImageFilter.GaussianBlur(3*ppm*sx)))
        bank=foreground & (shore<225)
        yy,xx=np.nonzero(bank if bank.any() else wet)
        dots=[]
        for i in rng.choice(len(xx),min(len(xx),4),replace=False):
            for u,v in rng.normal(0,[1.1*ppm,.4*ppm],size=(2,2)):
                px=xx[i]/sx+u;py=yy[i]/sy+v
                dots.append([[round(px,2),round(py,2)],[round(px+.8,2),round(py+.3,2)]])
        add('water-glints','Glints',dots,SPATTER,.94,opacity=57,gray=239)
    if 'plaza' in low:
        add('plaza-light','Plaza',strokes(low['plaza'],8,5),SOFT,12,opacity=35,gray=235)
    return size,masks,paths,passes


def obtain_native(cache, size, paths, passes, icc, dpi, lock_timeout=300):
    data=json.dumps([size,dpi,paths,passes],ensure_ascii=False,separators=(',',':')).encode()
    key=hashlib.sha256(data+Path(__file__).with_name('paint_site.jsx').read_bytes()+file_hash(icc).encode()).hexdigest()
    target=cache/key
    def load():
        meta=json.loads((target/'brushes.json').read_text('utf8'))
        if file_hash(target/'strokes.psd') != meta['sha256']:
            raise ValueError('Native brush checksum mismatch')
        return meta

    meta, hit = cached_result(target, load, lambda: _paint_native(target, size, paths, passes, icc, dpi, lock_timeout))
    return target/'strokes.psd',meta,hit


def _paint_native(target, size, paths, passes, icc, dpi, lock_timeout):
    with tempfile.TemporaryDirectory(dir=target.parent) as tempdir:
        temp=Path(tempdir)
        job=dict(size=size,dpi=dpi,icc=str(icc),stage=str(temp/'paths.psd'),output=str(temp/'strokes.psd'),paths=paths,
                 layers=[dict(name='registration',hidden=True,color='808080',loops=[[[0,0],[1,0],[1,1],[0,1]]])])
        (temp/'paths.json').write_text(json.dumps(job,ensure_ascii=False),'utf8')
        subprocess.run(['node',str(SCRIPTS/'stage_layered_psd.cjs'),str(temp/'paths.json')],check=True,stdout=subprocess.DEVNULL)
        (temp/'job.json').write_text(json.dumps(dict(stage=job['stage'],output=job['output'],passes=passes),ensure_ascii=False),'utf8')
        shell=shutil.which('pwsh') or 'powershell'
        subprocess.run([shell,'-NoProfile','-File',str(SCRIPTS/'invoke_photoshop.ps1'),'-ScriptPath',
                        str(SCRIPTS/'paint_site.jsx'),'-JobPath',str(temp/'job.json'),'-ReceiptPath',str(temp/'receipt.json'),
                        '-LockTimeoutSeconds',str(lock_timeout)],
                       check=True,stdout=subprocess.DEVNULL)
        receipt=json.loads((temp/'receipt.json').read_text('utf-8-sig'))
        meta=dict(key=target.name,sha256=file_hash(temp/'strokes.psd'),photoshop=receipt['version'],seconds=receipt['execution_seconds'],
                  passes=passes,stroke_counts={p['name']:len(p['lines']) for p in paths},actual_tools=receipt['result'])
        (temp/'brushes.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),'utf8')
        target.mkdir(exist_ok=True)
        for name in ('strokes.psd','receipt.json','brushes.json'):
            (temp/name).replace(target/name)
    return meta


def water_grain_field(stamp, width, frame, origin):
    """Keep native stipple at two viewing scales. Remove broad colour already carried by the water wash."""
    scales=[]
    for source, span in ((stamp,width),(stamp.transpose(Image.Transpose.ROTATE_90),round(width*1.49))):
        tile=source.resize((span,max(1,round(span*source.height/source.width))), Image.Resampling.LANCZOS)
        broad=tile.filter(ImageFilter.GaussianBlur(span/9))
        fine=byte_plane(128+np.asarray(tile,dtype=np.int16)-np.asarray(broad))
        scales.append(texture_window(fine,frame,origin))
    return Image.blend(scales[0],scales[1],.32)


def print_brushes(cfg, domains, contours, center, radius, out, cache, icc, swatch_width=None,
                  global_light=None, skip_lawn=False, lock_timeout=300):
    frame=cfg['map_frame']; ppm=cfg['dpi']/25.4*1000/cfg['scale']
    if global_light and global_light.get('light_from'):
        direction = list(global_light['light_from'])
    else:
        cast=cfg['training'].get('shadow_preset',{}).get('cast_offset_ratio',[-.38,.54]); norm=math.hypot(*cast) or 1
        direction=[-v/norm for v in cast]
    pres=cfg['presentation']
    if swatch_width is not None and (not math.isfinite(swatch_width) or swatch_width<=0):
        raise ValueError('Expected a positive water_grain_width_m')
    omit_lawn = bool(skip_lawn or cfg['training'].get('original_case_turf'))
    brush_domains = {key: value for key, value in domains.items()
                     if key != 'lawn' or not omit_lawn}
    size,masks,paths,passes=brush_paths(brush_domains,frame,contours,center,radius,ppm,direction,pres.get('secondary_center'),swatch_width is not None)
    if not passes:
        return [],{}
    source,meta,hit=obtain_native(cache,size,paths,passes,icc,cfg['dpi'],lock_timeout)
    psd=PSDImage.open(source)
    layers={l.name:l for l in psd if l.kind=='pixel'}
    def gray(name):
        im=layers[name].topil(apply_icc=False).convert('L')
        if layers[name].bbox!=(0,0,*size):
            raise ValueError('Unexpected native tonal layer extent: '+name)
        return np.asarray(im).astype(np.int16)
    mode=cfg['paint'].get('brush_medium', cfg['paint']['medium'])
    gain={'minimalist_matte_paper':.55,'watercolor_soft_wash':.82,'flat_vector_clean':.27,'celadon_ink_wash':.67,
          'collage_graphic':.58,'topographic_textured':1.13,'nightscape_luminous':.68}.get(mode,1.)
    rows=[]; changes={}
    def plate(domain,name,color,alpha):
        if domain=='water' and cfg.get('surface_finish'):
            weight=cfg['surface_finish']['wash']/gain
            alpha=alpha.point(lambda value:round(value*weight)) if isinstance(alpha,Image.Image) else alpha*weight
        alpha=alpha if isinstance(alpha,Image.Image) else byte_plane(alpha)
        clipped=ImageChops.multiply(alpha,masks[domain])
        if clipped.getbbox():
            image=Image.new('RGBA',size,'#'+color);image.putalpha(clipped)
            row=layer_record(image,frame,out/f'native-brush-{len(rows)}.png',name)
            row['domain']=domain;rows.append(row)
    if 'Grass' in layers:
        base=gray('Grass')
        if not cfg['presentation'].get('use_lawn_overlay'):
            soft=np.asarray(Image.fromarray(base.astype(np.uint8)).filter(ImageFilter.GaussianBlur(3)),dtype=np.int16)
            delta=base-soft+.20*(soft-128)
            plate('lawn','草坪肌理 · 原生炭笔暗纹','273827',np.maximum(-delta,0)*1.62*gain)
            plate('lawn','草坪肌理 · 原生炭笔亮纹','EDEABF',np.maximum(delta,0)*1.50*gain)
        for key,sign,name,ink in [('Dodge',1,'草坡受光 · PS 减淡','F3EEC4'),('Burn',-1,'草坡背光 · PS 加深','1D362F')]:
            if key in layers:
                difference=(gray(key)-base)*sign
                inside=np.asarray(masks['lawn'])!=0
                changed=difference[inside & (difference>0)]
                if changed.size==0 or np.any(difference[inside]<-1):
                    raise ValueError('Native '+key+' failed its signed luminance test')
                changes[key]=dict(pixels=int(changed.size),median=int(np.median(changed)),p95=float(np.percentile(changed,95)),max=int(changed.max()))
                plate('lawn',name,ink,np.maximum(difference,0)*1.8*gain)
    grain_record={}
    if 'Water' in layers:
        value=gray('Water')-128
        if 'WaterGrain' in layers:
            washed=Image.fromarray((value+128).astype(np.uint8)).filter(ImageFilter.GaussianBlur(.68*ppm))
            value=(np.asarray(washed,dtype=np.int16)-128)*1.45
        plate('water','水体深浅 · 原生柔边笔刷','283F50',np.maximum(-value,0)*1.6*gain)
        plate('water','水色浮光 · 原生炭笔','D5E4E6',np.maximum(value,0)*1.65*gain)
    if 'WaterGrain' in layers:
        sw,sh=min(512,size[0]),min(384,size[1])
        box=(sw//10,sh//6,sw-sw//10,sh-sh//6)
        stamp=layers['WaterGrain'].topil(apply_icc=False).convert('L').crop(box)
        if stamp.getextrema()[0]==stamp.getextrema()[1]:
            raise ValueError('Photoshop returned a flat water-grain swatch')
        width=max(1,round(swatch_width*ppm))
        origin=tuple(map(round,cfg['map_offset']))
        grain=np.asarray(water_grain_field(stamp,width,frame,origin),dtype=np.int16)-128
        plate('water','水面细纹 · 喷溅暗粒','283F50',np.maximum(-grain,0)*1.6*.74*gain)
        plate('water','水面细纹 · 喷溅浅粒','D5E4E6',np.maximum(grain,0)*1.65*.74*gain)
        grain_record=dict(native_layer='WaterGrain',source_box_px=box,widths_px=[width,round(width*1.49)],
                          width_m=swatch_width,origin_px=origin)
    # On pale, flat paving warm cream coincides with the stone even at the stroke centre.
    plaza_ink, plaza_strength = ('FFFFFF', .90) if mode=='flat_vector_clean' else ('FFF1DA', .68)
    for key,domain,name,color,amount in [('Glints','water','局部水光 · 原生喷溅笔刷','E3EEEE',.78),
                                         ('Plaza','plaza','主广场 · 原生柔光',plaza_ink,plaza_strength)]:
        if key in layers:
            layer=layers[key]; alpha=Image.new('L',size)
            alpha.paste(layer.topil(apply_icc=False).convert('RGBA').getchannel('A'),layer.bbox[:2])
            plate(domain,name,color,alpha.point(lambda a:round(a*amount*gain)))
    return rows,dict(source=str(source),cache_hit=hit,sha256=meta['sha256'],photoshop=meta['photoshop'],
                     passes=meta['actual_tools'].splitlines(),stroke_counts=meta['stroke_counts'],signed_luminance=changes,
                     water_grain=grain_record)

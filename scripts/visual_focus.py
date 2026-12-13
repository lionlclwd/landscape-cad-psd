"""Map approved focal features onto one site-clipped field for lawns, shrubs and tree groups."""
import math

import numpy as np
from PIL import Image, ImageChops, ImageFilter
from shapely.geometry import Polygon

from aesthetic_system import matches_forbidden, parse_forbidden_colors
from board_style import mix, surface_selection
from landscape_elements import GROUND_OBSTACLES
from site_light import byte_plane, focus_weight, mask_for
from trained_plan_assets import layer_record


def configure_hierarchy(cfg, geom):
    presentation=cfg.get('presentation') or {}
    paint=cfg.get('paint') or {}
    if not presentation or not paint or not geom.get('site'):
        return
    spec=presentation.get('focus') or {}
    radius=spec.get('radius_m',58)
    if type(radius) not in (int,float) or not math.isfinite(radius) or radius<=0:
        raise ValueError('presentation.focus.radius_m must be positive and finite')
    fade=presentation.get('context_fade',.20)
    if type(fade) not in (int,float) or not 0<=fade<=.30:
        raise ValueError('presentation.context_fade must be between 0 and 0.30')
    forbidden=parse_forbidden_colors(paint.get('forbidden_colors'))
    locked=set(paint.get('locked_roles') or [])
    anchored=bool(spec.get('paving_ids') or spec.get('primary_beds'))
    dark=paint.get('dark',False)
    base=paint.get('colors',{}).get('lawn',cfg['sites'])
    shade=mix('154934',base,.14) if not dark else '24534B'
    light=mix('D5EE95',base,.32) if not dark else '68AA83'
    if forbidden and any(matches_forbidden(color,forbidden) for color in (light,shade)):
        anchored=False
    active=anchored and 'site_base' not in locked
    cfg['visual_hierarchy']=dict(active=active,groves=anchored and 'planting' not in locked,
                                 shade=shade,light=light,dark=dark,radius_m=radius,
                                 paper=cfg['solid'],context_opacity=round(255*fade),site=[item['name'] for item in geom['site']])
    if not active:
        return
    cfg['training']['case_turf_deep_fields']={}
    rules=cfg['training']['surfaces']
    base_rule=next((row for row in rules if row.get('palette_role')=='lawn' and not row.get('turf_variant')),None)
    if base_rule:
        for rule in rules:
            if rule.get('palette_role') not in ('lawn','shade') or rule is base_rule:
                continue
            for field in ('asset','opacity','case_role','original_turf_tile','display_repeat_m','native_material_role',
                          'contrast','tone','layout','reflect_edges','case_flat_fill'):
                if field in base_rule:
                    rule[field]=base_rule[field]
                else:
                    rule.pop(field,None)
            rule.pop('turf_variant',None)
            rule['palette_role']='lawn'


def importance_field(cfg, domains, center, radius):
    frame=cfg['map_frame']
    width,height=frame[2]-frame[0],frame[3]-frame[1]
    columns,rows=max(2,math.ceil(width/5)),max(2,math.ceil(height/5))
    horizontal=frame[0]+(np.arange(columns,dtype=np.float32)[None,:]+.5)*width/columns
    vertical=frame[1]+(np.arange(rows,dtype=np.float32)[:,None]+.5)*height/rows
    spec=cfg['presentation']['focus']
    primary=set(spec.get('primary_beds',()))
    backdrop=set(spec.get('backdrop_beds',()))
    if primary & backdrop:
        raise ValueError('A focal lawn cannot also be a backdrop')
    lawns={item['name'].split()[0]:item for item in domains['lawn'][0]}
    missing=(primary|backdrop)-set(lawns)
    if missing:
        raise ValueError('Unregistered focus lawn: '+', '.join(sorted(missing)))
    anchors=[]
    if center is not None:
        anchors.append(('plaza',center,radius))
    for key in sorted(primary):
        loops=lawns[key]['loops']
        shape=Polygon(loops[0],loops[1:])
        point=shape.centroid
        if not shape.covers(point):
            point=shape.representative_point()
        anchors.append((key,(point.x,point.y),max(.80*radius,math.sqrt(shape.area/math.pi))))
    if not anchors:
        raise ValueError('A registered main focus is required')
    weight=np.zeros((rows,columns),dtype=np.float32)
    for _,point,reach in anchors:
        weight=1-(1-weight)*(1-focus_weight(horizontal,vertical,point,reach))
    secondary=cfg['presentation'].get('secondary_center')
    if secondary is not None:
        support=focus_weight(horizontal,vertical,secondary,.68*radius)
        weight+=.42*support*(1-weight)
    for key in sorted(backdrop & set(lawns)):
        loops=lawns[key]['loops']
        point=Polygon(loops[0],loops[1:]).representative_point()
        weight*=1-.28*(1-weight)*focus_weight(horizontal,vertical,(point.x,point.y),.64*radius)
    info=dict(anchors=anchors,secondary=secondary)
    return byte_plane(255*weight).resize((width,height),Image.Resampling.BICUBIC),info


def shrub_domains(cfg,geom):
    rules=list(reversed(cfg['training']['surfaces']))
    shrubs=[]
    exclusions=[]
    for group in ('fields','planting','extra'):
        for item in geom.get(group,[]):
            role=next((rule['palette_role'] for rule in rules if 'palette_role' in rule and
                       group in rule['groups'] and surface_selection(rule,item)),group)
            if role=='planting':
                shrubs.append(item)
            elif group=='extra':
                exclusions.append(item)
    shrubs.extend(geom.get('ground',[]))
    for group in ('court_base','hardscape_paving','walls','wall_tops','rocks','planter_rims',
                  'management_building','restroom','pergola','sculpture',*GROUND_OBSTACLES):
        exclusions.extend(geom.get(group,[]))
    return shrubs,exclusions


def lawn_legend(label,color,layers):
    keys={'阳光草坪':('primary','主景草坪'),'林下草地':('backdrop','陪景草地')}
    role,title=keys.get(label,(None,label))
    layer=next((item for item in layers if item['role']==role),None)
    if not layer:
        return label,color
    base=Image.new('RGB',(1,1),'#'+color)
    ink=Image.new('RGB',(1,1),'#'+layer['ink'])
    blend=ImageChops.screen if role=='primary' else ImageChops.multiply
    swatch=Image.blend(base,blend(base,ink),layer['layer_opacity']/255)
    return title,bytes(swatch.getpixel((0,0))).hex().upper()


def hierarchy_layers(cfg, geom, domains, center, radius, out, has_trees=False):
    config=cfg['visual_hierarchy']
    frame=cfg['map_frame']
    site=mask_for(geom['site'],[],frame)
    if not site.getbbox():
        raise ValueError('The project boundary does not intersect the map frame')
    summary=dict(config,frame=frame)
    layers=[]

    def plate(name,role,ink,alpha,blend,opacity):
        if alpha.getbbox() is None:
            return
        image=Image.new('RGBA',site.size,'#'+ink)
        image.putalpha(alpha)
        item=layer_record(image,frame,out/('focus-'+role+'.png'),name)
        layers.append(dict(item,role=role,ink=ink,blend_mode=blend,layer_opacity=opacity))

    if config['active'] or config['groves']:
        field,source=importance_field(cfg,domains,center,radius)
        summary.update(source)
        falloff=ImageChops.multiply(site,field.point(lambda value:round(255*(1-value/255)**1.16)))
        glade=ImageChops.multiply(site,field.point(lambda value:round(255*(value/255)**1.5)))
    if config['active'] and domains['lawn'][0]:
        lawn=mask_for(*domains['lawn'],frame)
        plate('陪景 · 深绿退后','backdrop',config['shade'],ImageChops.multiply(lawn,falloff),
              'multiply',125 if config['dark'] else 169)
        plate('主景 · 浅绿提亮','primary',config['light'],ImageChops.multiply(lawn,glade),
              'screen',51 if config['dark'] else 88)
    if config['groves']:
        shrubs,exclusions=shrub_domains(cfg,geom)
        if shrubs:
            summary['shrub_geometry']=[[item['name'] for item in rows] for rows in (shrubs,exclusions)]
            shrub=mask_for(shrubs,exclusions,frame)
            plate('陪景灌丛 · 收深','shrub_backdrop',config['shade'],ImageChops.multiply(shrub,falloff),
                  'multiply',113 if config['dark'] else 178)
            plate('主景灌丛 · 透光','shrub_primary',config['light'],ImageChops.multiply(shrub,glade),
                  'screen',36 if config['dark'] else 65)
        if has_trees:
            for name,role,mask,midpoint in [
                ('陪景树丛 · 压低中间调','crown_backdrop',falloff,104 if config['dark'] else 82),
                ('主景树丛 · 提亮中间调','crown_primary',glade,143 if config['dark'] else 156)]:
                if not mask.getbbox():
                    continue
                path=out/('focus-'+role+'.png')
                mask.save(path,compress_level=2)
                layers.append(dict(name=name,role=role,mask_file=str(path),left=frame[0],top=frame[1],
                                   blend_mode='luminosity',curve_midpoint=midpoint))
    outside=ImageChops.invert(site)
    if config['context_opacity'] and outside.getbbox():
        haze=outside.filter(ImageFilter.GaussianBlur(cfg['dpi']/25.4*5.5))
        plate('界外 · 保留路网与水纹','context',config['paper'],ImageChops.multiply(outside,haze),'normal',config['context_opacity'])
    return layers,summary

"""Recognize playing-line layouts in DXF model space and recursively transformed blocks."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import ezdxf
from ezdxf import bbox, units
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box
from shapely.strtree import STRtree

from _io_utils import configure_utf8_stdio
from cad_scope import frame_regions


@dataclass(frozen=True)
class Mark:
    id: str
    layer: str
    kind: str
    points: tuple
    radius: float = 0.0
    sweep: float = 0.0
    start_deg: float = 0.0
    clockwise: bool = False

    @property
    def bounds(self):
        if self.kind in ('arc', 'circle'):
            x,y=self.points[0];r=self.radius
            return x-r,y-r,x+r,y+r
        return (*map(min,zip(*self.points)),*map(max,zip(*self.points)))

    def evidence(self):
        out={'id':self.id,'layer':self.layer,'kind':self.kind,'points_m':self.points}
        if self.radius:
            start=math.radians(self.start_deg)
            sweep=math.radians(self.sweep)*(-1 if self.clockwise else 1)
            steps=max(4,math.ceil(abs(sweep)/(2*math.acos(1-min(.005/self.radius,1)))))
            center=self.points[0]
            path=[(center[0]+self.radius*math.cos(start+sweep*step/steps),
                   center[1]+self.radius*math.sin(start+sweep*step/steps)) for step in range(steps+1)]
            out.update(radius_m=self.radius,sweep_deg=self.sweep,path_m=path)
        if self.kind=='arc':out.update(start_angle_deg=self.start_deg,clockwise=self.clockwise)
        return out


SPORTS = {
    'badminton_doubles': ('羽毛球场（单双打标线）',13.40,6.10,'badminton'),
    'badminton_singles': ('羽毛球场（单打标线）',13.40,5.18,'badminton'),
    'pickleball': ('匹克球场',13.4112,6.096,'pickleball'),
    'tennis_doubles': ('网球场（单双打标线）',23.77,10.97,'tennis'),
    'tennis_singles': ('网球场（单打标线）',23.77,8.23,'tennis'),
    'volleyball': ('排球场',18.0,9.0,'volleyball'),
    'basketball_full': ('篮球场（全场）',28.0,15.0,'basketball'),
    'basketball_half': ('篮球场（半场／三人篮球布局）',15.0,11.0,'basketball'),
    'futsal': ('五人制足球场',40.0,20.0,'futsal'),
    'gateball': ('门球场',20.0,15.0,'gateball'),
    'table_tennis': ('乒乓球台',2.74,1.525,'table_tennis'),
}
SPORT_TEXT = {
    'badminton':r'羽毛球|badminton', 'pickleball':r'匹克球|pickleball',
    'tennis':r'(?<![乒台桌])网球|(?<!table )\btennis', 'volleyball':r'排球|volleyball',
    'basketball':r'篮球|basketball|三人籃球|籃球', 'futsal':r'五人(制|人)?足球|五人制球场|futsal|5[ -]a[ -]side',
    'gateball':r'门球|門球|gateball', 'table_tennis':r'乒乓球?|table\s*tennis|ping[- ]?pong',
}
PALETTE_FAMILY_MAP = {
    'badminton': 'badminton', 'pickleball': 'pickleball', 'tennis': 'tennis',
    'volleyball': 'volleyball', 'basketball': 'basketball', 'futsal': 'football_futsal',
    'gateball': 'gateball', 'table_tennis': 'table_tennis',
}
UNIT_CODES={'mm':4,'cm':5,'m':6,'ft':2,'in':1}
COURTS_CATALOG_PATH = Path(__file__).resolve().parents[1] / 'references' / 'courts-and-greenways.json'


@lru_cache(maxsize=1)
def _sports_palette_catalog():
    if not COURTS_CATALOG_PATH.exists():
        return {}
    return (json.loads(COURTS_CATALOG_PATH.read_text('utf-8')).get('sports_courts') or {})


def recommended_palette(family):
    catalog_key = PALETTE_FAMILY_MAP.get(family)
    entry = _sports_palette_catalog().get(catalog_key) if catalog_key else None
    if not entry:
        return None
    preset_key = entry['default_preset']
    preset = entry['presets'][preset_key]
    return {
        'sport': catalog_key,
        'default_preset': preset_key,
        'preset_cn': preset['name_cn'],
        'plan_harmonized_hex': preset['plan_harmonized_hex'],
        'real_world_hex': preset['real_world_hex'],
        'available_presets': list(entry['presets'].keys()),
    }


def sports_text(text):
    text=' '.join(text.strip().split()).lower()
    if len(text)>28 or re.search(r'规划说明|不应|不得|可设置|宜设置|[，。；;\n]',text):return set()
    return {family for family,pattern in SPORT_TEXT.items() if re.search(pattern,text,re.I)}


def metric_scale(doc, explicit=None):
    code=UNIT_CODES[explicit] if explicit else int(doc.units)
    if not code:raise ValueError('DXF has no assigned units. Supply --unit after checking a project dimension.')
    result=units.conversion_factor(code,units.M)
    return float(result), ('explicit '+explicit if explicit else 'DXF $INSUNITS '+str(code))


def axis_angle(a,b):
    return math.atan2(b[1]-a[1],b[0]-a[0]) % math.pi


def angle_diff(a,b):
    return abs((a-b+math.pi/2)%math.pi-math.pi/2)


def rotate(p,c,s):return (p[0]*c+p[1]*s,-p[0]*s+p[1]*c)


@dataclass(frozen=True)
class Frame:
    corners: tuple
    source: tuple
    layer: str
    length: float
    width: float
    angle: float
    center: tuple

    def local(self,pt):
        dx,dy=pt[0]-self.center[0],pt[1]-self.center[1]
        return rotate((dx,dy),math.cos(self.angle),math.sin(self.angle))

    def as_json(self):
        return {'ids':self.source,'layer':self.layer,'corners_m':self.corners,
                'dimensions_m':[round(self.length,4),round(self.width,4)],'angle_deg':round(math.degrees(self.angle),4)}


def as_frame(points, source, layer):
    pts=list(points)
    if len(pts)==5 and math.dist(pts[0],pts[-1])<.025:pts.pop()
    if len(pts)!=4:return None
    lengths=[math.dist(pts[i],pts[(i+1)%4]) for i in range(4)]
    if min(lengths)<1.4 or max(lengths)>110:return None
    if abs(lengths[0]-lengths[2])>.13 or abs(lengths[1]-lengths[3])>.13:return None
    angles=[axis_angle(pts[i],pts[(i+1)%4]) for i in range(4)]
    if max(abs(angle_diff(angles[i],angles[(i+1)%4])-math.pi/2) for i in range(4))>math.radians(1.0):return None
    pos=0 if lengths[0]>=lengths[1] else 1
    return Frame(tuple(pts),tuple(source),layer,(lengths[pos]+lengths[(pos+2)%4])/2,
                 (lengths[1-pos]+lengths[3-pos])/2,angles[pos],tuple(sum(p[k] for p in pts)/4 for k in range(2)))


def supported_size(frame, sport):
    _,l,w,_=SPORTS[sport]
    if sport=='futsal':return 24.8<=frame.length<=42.2 and 15.8<=frame.width<=25.2
    if sport=='basketball_half':return 13.6<=frame.length<=15.5 and 10.7<=frame.width<=14.4
    if sport=='gateball':return 19.5<=frame.length<=20.5 and 14.5<=frame.width<=15.5
    if sport=='table_tennis':return abs(frame.length-2.74)<=.08 and abs(frame.width-1.525)<=.06
    return abs(frame.length-l)<=max(.13,.021*l) and abs(frame.width-w)<=max(.12,.021*w)


def signature(frame):
    return tuple(sorted((round(x,2),round(y,2)) for x,y in frame.corners))


def line_frames(marks):
    """Close a four-line perimeter from endpoints. Internal singles/tramlines may end at a baseline's interior."""
    result={}
    bands=(
        ([m for m in marks if m.kind=='line' and 4.8<=math.dist(*m.points)<=44], 26.0, .15),
        ([m for m in marks if m.kind=='line' and (1.45<=math.dist(*m.points)<=1.60 or 2.65<=math.dist(*m.points)<=2.83)], 3.0, .08),
    )
    for lines, pad, end_tol in bands:
        if len(lines)<4:continue
        tree=STRtree([LineString(m.points) for m in lines])
        for i,line in enumerate(lines):
            a,b=line.points;length=math.dist(a,b); ang=axis_angle(a,b)
            # Examine only nearby complete candidate far sidelines, never infinite line intersections.
            qbox=box(min(a[0],b[0])-pad,min(a[1],b[1])-pad,max(a[0],b[0])+pad,max(a[1],b[1])+pad)
            for j in tree.query(qbox):
                if j<=i:continue
                other=lines[j];d,c=other.points
                if abs(length-math.dist(c,d))>.14 or angle_diff(ang,axis_angle(c,d))>math.radians(1):continue
                if math.dist(a,c)<math.dist(a,d):c,d=d,c
                frame=as_frame((a,b,c,d),(line.id,other.id),line.layer)
                if frame is None or not any(supported_size(frame,k) for k in SPORTS):continue
                cross=[]
                for start,end in ((a,d),(b,c)):
                    bounds=LineString((start,end)).buffer(end_tol,cap_style='square').envelope
                    match=next((lines[k] for k in tree.query(bounds) if k not in (i,j)
                                and ((math.dist(lines[k].points[0],start)<end_tol and math.dist(lines[k].points[1],end)<end_tol)
                                  or (math.dist(lines[k].points[0],end)<end_tol and math.dist(lines[k].points[1],start)<end_tol))),None)
                    if match is None:break
                    cross.append(match.id)
                if len(cross)==2:
                    frame=as_frame((a,b,c,d),(line.id,other.id,*cross),line.layer);result.setdefault(signature(frame),frame)
    return list(result.values())


def source_name(entity):
    src=entity.source_of_copy if entity.is_virtual else entity
    return (src.dxf.get('handle') if src else '') or '?'


class ModelGeometry:
    def __init__(self,doc,scale,roots,scopes):
        self.doc,self.scale=doc,scale
        self.scopes=scopes;self.segments=[];self.frames=[];self.labels=[];self.discarded=defaultdict(int)
        self.layer_cache={}; self.root_blocks={}; self.seeds=roots
        self.named_courts={}

    def visible(self,ent,layer):
        if layer not in self.layer_cache:
            obj=self.doc.layers.get(layer) if layer in self.doc.layers else None
            self.layer_cache[layer]=not obj or (not obj.is_frozen() and not obj.is_off())
        return self.layer_cache[layer] and not ent.dxf.get('invisible',0)

    def metres(self,v):return (float(v[0])*self.scale,float(v[1])*self.scale)

    def circular_mark(self,entity,ident,layer):
        kind=entity.dxftype().lower()
        radius=entity.dxf.radius*self.scale
        if not .08<=radius<=10 or abs(entity.dxf.extrusion.normalize().z)<.999999:return
        center=self.metres(entity.ocs().to_wcs(entity.dxf.center))
        if kind=='circle':
            mark=Mark(ident,layer,kind,(center,),radius,360)
        else:
            start=self.metres(entity.start_point)
            angle=math.degrees(math.atan2(start[1]-center[1],start[0]-center[0]))
            sweep=(entity.dxf.end_angle-entity.dxf.start_angle)%360
            mark=Mark(ident,layer,kind,(center,),radius,sweep,angle,entity.dxf.extrusion.z<0)
        if self.intersects(mark.bounds):self.segments.append(mark)

    def intersects(self,coords):
        if not self.scopes:return True
        l,b,r,t=coords
        return any(not(r<a or l>c or t<z or b>d) for a,z,c,d in self.scopes)

    def visit(self,ent,base='',inherited='0',ancestors=(),root=None):
        typ=ent.dxftype(); layer=ent.dxf.get('layer','0');layer=inherited if layer=='0' else layer
        if not self.visible(ent,layer):self.discarded['hidden']+=1;return
        sid=source_name(ent); sid=(base+'/'+sid) if base else sid
        if typ=='INSERT':
            if len(ancestors)>=16 or ent.dxf.name in ancestors:self.discarded['recursive_or_excess_depth']+=1;return
            if root is None:root=sid;self.root_blocks[root]=ent.dxf.name
            for idx,ref in enumerate(ent.multi_insert() if ent.mcount>1 else [ent]):
                path=sid+('@'+str(idx) if ent.mcount>1 else '')
                families=sports_text(ref.dxf.name)
                first=len(self.segments)
                for element in ref.virtual_entities():self.visit(element,path,layer,ancestors+(ref.dxf.name,),root)
                for attr in ref.attribs:self.visit(attr,path,layer,ancestors+(ref.dxf.name,),root)
                if families in ({'badminton'}, {'basketball'}) and len(self.segments)>first:
                    self.named_courts[path]=(ref.dxf.name,layer,next(iter(families)),self.segments[first:])
            return
        if typ in ('TEXT','MTEXT','ATTRIB'):
            text=ent.plain_text();families=sports_text(text)
            if families:self.labels.append({'id':sid,'text':text,'families':sorted(families),'point_m':self.metres(ent.dxf.insert),'layer':layer})
            return
        if typ in ('CIRCLE','ARC'):
            self.circular_mark(ent,sid,layer)
            return
        if typ=='LINE':pts=[self.metres(ent.dxf.start),self.metres(ent.dxf.end)];closed=False
        elif typ in ('LWPOLYLINE','POLYLINE'):
            if typ=='POLYLINE' and not (ent.is_2d_polyline or ent.is_3d_polyline):return
            pts=[self.metres(p) for p in ent.vertices_in_wcs()] if typ=='LWPOLYLINE' else [self.metres(p) for p in ent.points_in_wcs()]
            closed=ent.closed if typ=='LWPOLYLINE' else ent.is_closed
            if not pts:return
            if getattr(ent,'has_arc',False) or (typ=='POLYLINE' and any(abs(v.dxf.get('bulge',0))>1e-7 for v in ent.vertices)):
                if self.intersects((*map(min,zip(*pts)),*map(max,zip(*pts)))):
                    for index,seg in enumerate(ent.virtual_entities()):
                        # Bulged court markings use true radii. Give generated pieces stable path IDs.
                        if seg.dxftype()=='ARC':
                            self.circular_mark(seg,sid+'#'+str(index),layer)
                        elif seg.dxftype()=='LINE':self.segments.append(Mark(sid+'#'+str(index),layer,'line',(self.metres(seg.dxf.start),self.metres(seg.dxf.end))))
                return
        else:return
        if len(pts)<2 or not self.intersects((*map(min,zip(*pts)),*map(max,zip(*pts)))):return
        if closed or (len(pts)==5 and math.dist(pts[0],pts[-1])<=.025):
            f=as_frame(pts,(sid,),layer)
            if f:self.frames.append(f)
        for index,(a,b) in enumerate(zip(pts,pts[1:]+([pts[0]] if closed else []))):
            length=math.dist(a,b)
            if .1<=length<=110 or (.001<=length<.1 and any(sports_text(name) for name in ancestors)):
                self.segments.append(Mark(sid if len(pts)==2 else sid+'#'+str(index),layer,'line',(a,b)))

    def collect(self, chosen_roots=None):
        cache=bbox.Cache()
        for ent in self.doc.modelspace():
            if ent.dxftype()=='INSERT' and self.scopes:
                if chosen_roots is not None:
                    if ent.dxf.handle not in chosen_roots:continue
                else:
                    # Block insertion points can be hundreds of km from the transformed geometry.
                    name=ent.dxf.name
                    if name not in self.block_bounds:
                        block=self.doc.blocks.get(name)
                        self.block_bounds[name]=bbox.extents(block,fast=True,cache=cache) if block else None
                    ext=self.block_bounds[name]
                    if ext and ext.has_data:
                        transforms=ent.multi_insert() if ent.mcount>1 else [ent]
                        relevant=False
                        for child in transforms:
                            pts=[self.metres(p) for p in child.matrix44().transform_vertices(ext.cube_vertices())]
                            if self.intersects((*map(min,zip(*pts)),*map(max,zip(*pts)))):relevant=True;break
                        if not relevant:continue
            self.visit(ent)


def feature_match(frame, marks, sport):
    # Normalize around the actual playing line for orientation and the minor deviations in schematic CAD.
    l,w=frame.length,frame.width; tol=max(.085,min(.16,w*.013)); used={}
    lines=[];curves=[]
    for m in marks:
        if m.kind!='line':
            x,y=frame.local(m.points[0]);curves.append((x,y,m));continue
        a,b=map(frame.local,m.points)
        if abs(a[0]-b[0])<=tol:lines.append(('x',(a[0]+b[0])/2,*sorted((a[1],b[1])),m))
        elif abs(a[1]-b[1])<=tol:lines.append(('y',(a[1]+b[1])/2,*sorted((a[0],b[0])),m))

    def span(tag,axis,at,left,right,t=None):
        t=tol if t is None else t
        pieces=sorted(((lo,hi,m) for d,pos,lo,hi,m in lines if d==axis and abs(pos-at)<=t and hi>left-t and lo<right+t), key=lambda x:x[0]);reach=left;selected=[]
        for lo,hi,m in pieces:
            if lo>reach+max(t,.15):break
            if hi>reach:reach=hi;selected.append(m)
            if reach>=right-t:used[tag]=selected;return True
        return False

    def pair(tag,axis,at,lo,hi,t=None):
        return all([span(tag+'-',axis,-at,lo,hi,t),span(tag+'+',axis,at,lo,hi,t)])

    def curve(tag,radius,position='center',min_sweep=70):
        for x,y,m in curves:
            if abs(m.radius-radius)>max(.16,radius*.055) or m.sweep<min_sweep:continue
            if position=='center':ok=math.hypot(x,y)<.32
            elif position=='end':ok=abs(x)>l*.22 and abs(y)<w*.32
            else:ok=(abs(x)>l*.24 and abs(y)<w*.36) or (abs(y)>w*.20 and abs(x)<l*.36)
            if ok:used[tag]=[m];return True
        return False

    center=span('net_or_halfway','x',0,-w/2,w/2)
    ok=False
    if sport.startswith('badminton') or sport=='pickleball':
        badminton=sport.startswith('badminton');nominal=13.4 if badminton else 13.4112;dist=(1.98 if badminton else 2.1336)*l/nominal
        services=pair('short_service' if badminton else 'nonvolley','x',dist,-w/2,w/2,.12 if badminton else .105)
        halves=all([span('center_service_left','y',0,-l/2,-dist),span('center_service_right','y',0,dist,l/2)])
        # Pickleball has neither tramlines nor badminton rear-service offsets. The 1.98/2.13 m distances alone are insufficient.
        rear=pair('long_doubles_service' if badminton else 'badminton_rear','x',l/2-.76*l/13.4,-w/2,w/2)
        sides=pair('singles_sidelines' if badminton else 'badminton_tram','y',w/2-.46*w/6.10,-l/2,l/2)
        if badminton:
            ok=services and halves and ((rear and sides) if sport.endswith('doubles') else (center and not sides))
        else:ok=services and halves and not rear and not sides
    elif sport.startswith('tennis'):
        single_width=8.23*w/10.97 if sport.endswith('doubles') else w
        distance=6.40*l/23.77
        services=pair('service_lines','x',distance,-single_width/2,single_width/2)
        divider=span('central_service','y',0,-distance,distance)
        alleys=pair('singles_sidelines','y',single_width/2,-l/2,l/2) if sport.endswith('doubles') else True
        ok=services and divider and alleys
    elif sport=='volleyball':
        ok=pair('attack','x',3*l/18,-w/2,w/2) and center
    elif sport in ('basketball_full','basketball_half'):
        middle=curve('center_circle',1.80,min_sweep=275);end=curve('free_throw_arc',1.80,'end' if sport.endswith('full') else 'half_end',115)
        three=curve('three_point_arc',6.75,'end' if sport.endswith('full') else 'half_end',70)
        ok=middle and center and (end or three) if sport.endswith('full') else end and three
    elif sport=='futsal':
        middle=curve('center_circle',3.0,min_sweep=275); end=curve('penalty_arc',6,'end',45)
        ok=middle and center and end
    elif sport=='gateball':
        outer_ok=False
        offsets=sorted({round(abs(pos)-l/2, 2) for d,pos,_,_,_ in lines if d=='x' and .50<=abs(pos)-l/2<=1.30})
        for off in offsets:
            if pair('outer_restriction_end','x',l/2+off,-w/2,w/2,.15) and pair('outer_restriction_side','y',w/2+off,-l/2,l/2,.15):
                outer_ok=True
                break
        pole_ok=curve('center_pole',0.20,position='center',min_sweep=275)
        ok=outer_ok or pole_ok
    elif sport=='table_tennis':
        tt_tol=max(.06, tol)
        net=span('net_or_halfway','x',0,-w/2,w/2,tt_tol)
        doubles=span('doubles_center','y',0,-l/2,l/2,tt_tol)
        ok=net and doubles
    return ok,used


def classify_frame(frame, marks, labels):
    alternatives=[s for s in SPORTS if supported_size(frame,s)]
    if not alternatives:return None
    poly=Polygon(frame.corners);near=[t for t in labels if poly.covers(Point(t['point_m']))]
    candidates=[];confirmed=[]
    for s in alternatives:
        name,_,_,family=SPORTS[s];match,features=feature_match(frame,marks,s);support=[t for t in near if family in t['families']]
        if s=='table_tennis' and not support:
            support=[t for t in labels if family in t['families'] and poly.buffer(5.0).covers(Point(t['point_m']))]
        if not match and s=='gateball' and support:
            match=True
        if not match and s=='table_tennis' and 'net_or_halfway' in features and support:
            match=True
        candidates.append({'type':s,'name':name,'signature_complete':match,'features':{k:[m.id for m in v] for k,v in features.items()},'spatial_labels':[t['id'] for t in support]})
        if match:confirmed.append((s,features))
    # A singles court can be nested in the doubles outline. Duplicate-type reconciliation happens across frames.
    chosen=confirmed[0][0] if len(confirmed)==1 else None
    families={SPORTS[s][3] for s,_ in confirmed}
    conflict=bool(near and families and any(not (set(t['families']) & families) for t in near))
    status='confirmed_markings' if chosen and not conflict else ('multi_sport_markings' if len(families)>1 and not conflict else 'review')
    if status=='review':chosen=None
    lines={}
    for m in marks:
        if m.id in frame.source:lines[m.id]=m.evidence()
        elif any(m.id.startswith(s+'#') for s in frame.source):lines[m.id]=m.evidence()
    for _,features in confirmed:
        for values in features.values():
            for m in values:lines[m.id]=m.evidence()
    palette = recommended_palette(SPORTS[chosen][3]) if chosen else None
    return {'status':status,'type':chosen,'label':SPORTS[chosen][0] if chosen else ('多功能球场' if status=='multi_sport_markings' else '矩形活动面待核'),
            'playing_area':frame.as_json(),'candidates':candidates,'marks':[lines[i] for i in sorted(lines)],'labels_inside':near,'label_conflict':conflict,
            'recommended_palette':palette}


def schematic_evidence(family, frame, marks):
    if family=='basketball':
        if not (7<=frame.length<=13.6 and 5<=frame.width<=11):return None
        rims=[mark for mark in marks if mark.kind=='circle' and .19<=mark.radius<=.25]
        arcs=[mark for mark in marks if mark.kind=='arc' and 1.70<=mark.radius<=1.90 and mark.sweep>=70]
        for rim in rims:
            matching=[arc for arc in arcs if 3.95<=math.dist(arc.points[0],rim.points[0])<=4.45]
            for index,first in enumerate(matching):
                for other in matching[index+1:]:
                    if math.dist(first.points[0],other.points[0])<.08 and abs(math.remainder(first.start_deg-other.start_deg,360))>45:
                        return {'rim':[rim.id],'free_throw_arcs':[first.id,other.id]}
        return None
    if not supported_size(frame,'badminton_doubles'):return None
    segments=[]
    for mark in marks:
        if mark.kind!='line':continue
        start,end=map(frame.local, mark.points)
        for axis in (0,1):
            if abs(start[axis]-end[axis])<.04:
                segments.append((axis,(start[axis]+end[axis])/2,*sorted((start[1-axis],end[1-axis])),mark.id))
    features={}
    inset_lengths=[abs(pos) for axis,pos,low,high,_ in segments if axis==0 and .43*frame.length<abs(pos)<.48*frame.length
                   and low<-.36*frame.width and high>.36*frame.width]
    inset_widths=[abs(pos) for axis,pos,low,high,_ in segments if axis==1 and .37*frame.width<abs(pos)<.46*frame.width
                  and low<-.42*frame.length and high>.42*frame.length]
    if not inset_lengths or not inset_widths:return None
    half_length=max(inset_lengths)
    half_width=max(inset_widths)
    short_service=half_length*1.98/6.70
    for side in (-1,1):
        for name,axis,offset,low,high in (
                ('short_service',0,short_service,-half_width,half_width),('rear_service',0,half_length-.76,-half_width,half_width),
                ('singles_sideline',1,half_width-.46,-half_length,half_length),('centre_split',1,0,*sorted((side*half_length,side*short_service)))):
            found=[ident for direction,pos,left,right,ident in segments if direction==axis and abs(pos-side*offset)<.12
                   and abs(left-low)<.14 and abs(right-high)<.14]
            if not found:return None
            features.setdefault(name,[]).extend(found)
    return features


def unit_review(doc):
    """Report a plausible conflicting scale without changing the model's units."""
    parents=defaultdict(set)
    relevant=set()
    for block in doc.blocks:
        if block.is_any_layout:continue
        name=block.name.casefold()
        if sports_text(name) in ({'badminton'},{'basketball'}):relevant.add(name)
        for ref in block.query('INSERT'):
            parents[ref.dxf.name.casefold()].add(name)
    pending=list(relevant)
    while pending:
        for parent in parents[pending.pop()]-relevant:
            relevant.add(parent)
            pending.append(parent)
    evidence=defaultdict(list)
    for root in doc.modelspace().query('INSERT'):
        if root.dxf.name.casefold() not in relevant:continue
        for unit in ('m','cm','mm'):
            if UNIT_CODES[unit]==doc.units:continue
            scale,_=metric_scale(doc,unit)
            probe=ModelGeometry(doc,scale,(),[])
            probe.visit(root)
            for ident,(name,layer,family,marks) in probe.named_courts.items():
                outline=MultiPoint([point for mark in marks if mark.kind=='line' for point in mark.points]).minimum_rotated_rectangle
                if outline.geom_type!='Polygon':continue
                frame=as_frame(outline.exterior.coords,(ident,),layer)
                if frame and (schematic_evidence(family,frame,marks) or any(
                        spec[3]==family and supported_size(frame,key) and feature_match(frame,marks,key)[0]
                        for key,spec in SPORTS.items())):
                    evidence[unit].append(dict(handle=ident,block=name,dimensions_m=frame.as_json()['dimensions_m']))
    if evidence:
        return dict(status='check_units',insunits=doc.units,candidates=dict(evidence),
                    action='Verify a project dimension and boundary before overriding the drawing units.')
    return None


def distinct_courts(records):
    areas=[Polygon(row['playing_area']['corners_m']) for row in records]
    spatial=STRtree(areas)
    kept={}
    for index in sorted(range(len(records)),key=lambda pos:-areas[pos].area):
        area,record=areas[index],records[index]
        for other in spatial.query(area.centroid):
            if other not in kept:continue
            selected,previous=records[other],areas[other]
            if selected['type']!=record['type'] or not selected['type']:continue
            if previous.hausdorff_distance(area)>.16 or previous.intersection(area).area<.975*previous.area:continue
            selected.setdefault('coincident_frames',[]).append(record['playing_area']['ids'])
            break
        else:
            kept[index]=record
    return list(kept.values())


def reconcile_occurrences(geo, records, enclosures):
    for path,(name,layer,family,marks) in geo.named_courts.items():
        if len(marks)<8:continue
        vertices=[point for mark in marks if mark.kind=='line' for point in mark.points]
        outline=MultiPoint(vertices).minimum_rotated_rectangle
        if outline.geom_type!='Polygon':continue
        frame=as_frame(outline.exterior.coords,(path,),layer)
        if not frame:continue
        attached=[record for record in records if all(key.startswith(path+'/') for key in record['playing_area']['ids'])
                  and outline.buffer(.08).covers(Polygon(record['playing_area']['corners_m']))]
        if any(record['status']!='review' for record in attached):continue
        if family=='badminton':
            if not attached:continue
            actual=max(attached,key=lambda record:Polygon(record['playing_area']['corners_m']).area)
            frame=as_frame(actual['playing_area']['corners_m'],(path,),layer)
            if not frame or abs(Polygon(frame.corners).area-outline.area)>1:continue
        evidence=schematic_evidence(family,frame,marks)
        if not evidence:continue
        area=Polygon(frame.corners)
        inside=[item.source[0] for item in enclosures if Polygon(item.corners).buffer(.05).covers(area)]
        if enclosures and not inside:continue
        labels=[label for label in geo.labels if area.covers(Point(label['point_m']))]
        if any(family not in label['families'] for label in labels):continue
        court_type='badminton_schematic' if family=='badminton' else 'basketball_practice'
        label='羽毛球场（示意标线）' if family=='badminton' else '篮球练习区（非标准）'
        contained=area.buffer(.05)
        linework=[]
        for mark in marks:
            stroke=mark.evidence()
            if contained.covers(LineString(stroke.get('path_m',stroke['points_m']))):linework.append(stroke)
        records[:]=[record for record in records if record not in attached]
        records.append(dict(type=court_type,status='identified_schematic',label=label,block_name=name,
                            playing_area={**frame.as_json(),'basis':'marking_envelope' if family=='basketball' else 'outer_frame'},
                            candidates=[dict(type=court_type,name=label,signature_complete=False,features=evidence)],
                            labels_inside=labels,marks=linework,
                            label_conflict=False,recommended_palette=recommended_palette(family),enclosures=inside))


def recognize(doc, *, unit=None, enclosure_ids=(), bounds_m=None, frame_handles=()):
    scale,unit_source=metric_scale(doc,unit);enclosures=[];scopes=[]
    regions=[region.buffer(.01) for region in frame_regions(doc,frame_handles,scale)]
    scopes.extend(region.bounds for region in regions)
    for handle in enclosure_ids:
        e=doc.entitydb.get(handle)
        if e is None or e.dxftype()!='LWPOLYLINE' or not e.closed:raise ValueError('Expected a closed LWPOLYLINE enclosure: '+handle)
        points=[(p.x*scale,p.y*scale) for p in e.vertices_in_wcs()];frame=as_frame(points,(handle,),e.dxf.layer)
        if not frame:raise ValueError('Selected enclosure is not a rectangle: '+handle)
        enclosures.append(frame);scopes.append(Polygon(points).buffer(.3).bounds)
    if bounds_m:scopes.append(tuple(bounds_m))
    geo=ModelGeometry(doc,scale,enclosure_ids,scopes);geo.block_bounds={};geo.collect()
    candidates={};cluster=defaultdict(list)
    for m in geo.segments:
        if m.kind=='line':cluster[(m.id.rsplit('/',1)[0] if '/' in m.id else '',m.layer)].append(m)
    for marks in cluster.values():
        for f in line_frames(marks):candidates.setdefault(signature(f),f)
    for f in geo.frames:candidates.setdefault(signature(f),f)
    index=STRtree([box(*m.bounds) if m.bounds[0]!=m.bounds[2] and m.bounds[1]!=m.bounds[3] else LineString(m.points) if m.kind=='line' else Point(m.points[0]) for m in geo.segments]);records=[];unassigned=[]
    polys=[Polygon(f.corners) for f in enclosures]
    for frame in candidates.values():
        if not any(supported_size(frame,s) for s in SPORTS):continue
        poly=Polygon(frame.corners);inside=[f.source[0] for f,p in zip(enclosures,polys) if p.buffer(.05).covers(poly)]
        if enclosures and not inside:continue
        qpad=1.40 if supported_size(frame,'gateball') else .20
        subset=[geo.segments[i] for i in index.query(poly.buffer(qpad))]
        record=classify_frame(frame,subset,geo.labels)
        record['enclosures']=inside;records.append(record)
    # Confirmed doubles and their contained singles layout describe one playing field.
    reconcile_occurrences(geo,records,enclosures)
    if regions:
        records=[record for record in records if any(region.covers(Polygon(record['playing_area']['corners_m'])) for region in regions)]
    known_doubles=[r for r in records if r['status']=='confirmed_markings' and r['type'].endswith('doubles')]
    confirmed=[];reviews=[]
    for r in records:
        p=Polygon(r['playing_area']['corners_m'])
        if r['type'] and r['type'].endswith('singles') and any(d['type'].split('_')[0]==r['type'].split('_')[0] and Polygon(d['playing_area']['corners_m']).buffer(.08).covers(p) for d in known_doubles):continue
        if r['status']=='review':reviews.append(r)
        else:confirmed.append(r)
    confirmed=distinct_courts(confirmed)
    matched_labels={label['id'] for r in confirmed for label in r['labels_inside']}
    for label in geo.labels:
        if label['id'] not in matched_labels and (not regions or any(region.covers(Point(label['point_m'])) for region in regions)):unassigned.append(label)
    confirmed.sort(key=lambda r:(r['enclosures'],min(r['playing_area']['ids'])))
    return {'schema_version':1,'unit_source':unit_source,'metres_per_unit':scale,'scope_bounds_m':scopes,'enclosures':[f.as_json() for f in enclosures],
            'courts':confirmed,'review_candidates':reviews,'unassigned_labels':unassigned,'coverage':{'visible_segments_and_curves':len(geo.segments),'hidden_entities_or_occurrences':geo.discarded['hidden'],
            'cyclic_or_depth_limited_blocks':geo.discarded['recursive_or_excess_depth']},'count':len(confirmed)}


def main():
    configure_utf8_stdio()
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('dxf',type=Path);p.add_argument('--output',required=True,type=Path);p.add_argument('--unit',choices=UNIT_CODES);p.add_argument('--enclosure',action='append',default=[]);p.add_argument('--bounds-m',type=float,nargs=4,metavar=('X0','Y0','X1','Y1'));a=p.parse_args()
    result=recognize(ezdxf.readfile(a.dxf),unit=a.unit,enclosure_ids=a.enclosure,bounds_m=a.bounds_m)
    with a.dxf.open('rb') as stream:result['source_sha256']=hashlib.file_digest(stream,'sha256').hexdigest()
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf8')
    schematic=sum(row['status']=='identified_schematic' for row in result['courts'])
    print(json.dumps({'confirmed':result['count']-schematic,'schematic':schematic,'review':len(result['review_candidates']),'types':[r['type'] for r in result['courts']],'report':str(a.output)},ensure_ascii=False))


if __name__=='__main__':main()

"""Recognize nested landscape contours in metres without assigning surveyed elevations."""
import math
import re
from collections import defaultdict

import numpy as np
from ezdxf import path
from PIL import Image, ImageDraw, ImageFilter
from shapely import STRtree, union_all
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize

from .cad_scope import frame_regions


TERRAIN = re.compile(r'^(?:yyy)?dx$|草坡|地形|等高线|terrain|contour',re.I)
EXCLUDE = re.compile(r'挡墙|台阶|踏步|楼梯|屋顶|屋面|水景|水池|跑道|球场|铺装|道路|原始|现状|测量|track|pool|stair|road|roof|survey|existing',re.I)


def contour_rings(records, max_gap_m=.32):
    pieces=[(handle,line) for handle,line in records if not line.is_empty and line.length>.025]
    if not pieces:
        return []
    ends=[(index,Point(line.coords[side])) for index,(_,line) in enumerate(pieces)
          if not line.is_closed for side in (0,-1)]
    neighbors={}
    nodes=STRtree([point for _,point in ends])
    for index,(owner,point) in enumerate(ends):
        nearby=nodes.query(point,predicate='dwithin',distance=max_gap_m)
        choices=sorted((point.distance(ends[other][1]),int(other)) for other in nearby if ends[other][0]!=owner)
        if choices and (len(choices)==1 or choices[1][0]-choices[0][0]>.005):
            neighbors[index]=choices[0][1]
    bridges=[]
    for index,other in neighbors.items():
        if index<other and neighbors.get(other)==index:
            link=LineString([ends[index][1],ends[other][1]])
            if link.length>.00005:
                bridges.append(link)
    lines=[line for _,line in pieces]
    network=union_all(lines+bridges,grid_size=.0001)
    tree=STRtree(lines)
    joins=STRtree(bridges)
    results=[]
    for face in polygonize(network):
        ring=Polygon(face.exterior)
        if not ring.is_valid or ring.area<1 or len(ring.simplify(.04).exterior.coords)<9:
            continue
        if ring.area/ring.minimum_rotated_rectangle.area>.96:
            continue
        edge=ring.exterior.buffer(.005)
        handles=sorted({pieces[index][0] for index in tree.query(edge) if
                        lines[index].intersection(edge).length>.8*lines[index].length})
        gaps=[bridges[index].length for index in joins.query(edge,predicate='covers')]
        if handles and sum(gaps)<.04*ring.length:
            results.append(dict(shape=ring,handles=handles,max_join_m=round(max(gaps,default=0),4)))
    return sorted(results,key=lambda item:-item['shape'].area)


def nested_mounds(records):
    rings=contour_rings(records)
    if len(rings)<3:
        return []
    tree=STRtree([item['shape'] for item in rings])
    children=defaultdict(list)
    contained=set()
    for index,item in enumerate(rings):
        shape=item['shape']
        parents=[other for other in tree.query(shape,predicate='within') if other<index]
        if not parents:
            continue
        parent=max(parents)
        outer=rings[parent]['shape']
        spacing=(outer.area-shape.area)*2/(outer.length+shape.length)
        if .20<=spacing<=6 and outer.boundary.distance(shape)>.08:
            children[parent].append(index)
            contained.add(index)
    results=[]
    for index,outer in enumerate(rings):
        if index in contained or outer['shape'].area<6:
            continue
        chain=[outer]
        while len(children[index])==1:
            index=children[index][0]
            chain.append(rings[index])
        if len(chain)<3:
            continue
        edge=outer['shape']
        if 4*math.pi*edge.area/edge.length**2>.98:
            continue
        results.append(chain)
    return results


def drawing_mounds(doc,scale,frames=()):
    scope=frame_regions(doc,frames,scale) if frames else []
    by_layer=defaultdict(list)
    terrain_layers={layer.dxf.name for layer in doc.layers if TERRAIN.search(layer.dxf.name)
                    and not EXCLUDE.search(layer.dxf.name) and not layer.is_off() and not layer.is_frozen()}
    for entity in doc.modelspace():
        layer=entity.dxf.layer
        if layer not in terrain_layers or entity.dxf.get('invisible',0):
            continue
        if entity.dxftype() not in ('LINE','ARC','LWPOLYLINE','POLYLINE','SPLINE'):
            continue
        points=[(point.x*scale,point.y*scale) for point in path.make_path(entity).flattening(.006/scale,segments=4)]
        if len(points)>=2:
            by_layer[layer].append((entity.dxf.handle,LineString(points)))
    for layer,records in by_layer.items():
        for levels in nested_mounds(records):
            if not scope or any(frame.covers(levels[0]['shape']) for frame in scope):
                yield layer,levels


def mound_record(layer,levels):
    return dict(layer=layer,role='grass_mound',label='草坡微绿地',status='identified_schematic',
                level_count=len(levels),elevation_m=None,outer_contour_bounds_m=list(levels[0]['shape'].bounds),
                contours=[dict(handles=item['handles'],area_m2=round(item['shape'].area,3),
                               max_join_m=item['max_join_m']) for item in levels])


def mound_lighting(rings,box,ppm):
    left,top,right,bottom=box
    height=np.zeros((bottom-top,right-left),dtype=np.float32)
    for ring in rings:
        band=Image.new('L',(right-left,bottom-top))
        ImageDraw.Draw(band).polygon([(point[0]-left,point[1]-top) for point in ring],fill=255)
        softened=band.filter(ImageFilter.GaussianBlur(max(1,.47*ppm)))
        height+=np.asarray(softened,dtype=np.float32)/(255*len(rings))
    vertical,horizontal=np.gradient(height)
    slope=(vertical-horizontal)*ppm
    tone=height*.27-.10+slope*1.05
    return tuple(Image.fromarray(np.uint8(np.clip(sign*tone,0,.48)*255)) for sign in (1,-1))

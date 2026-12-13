"""Shared planting structure for crown placement and editable understory footprints."""
import math
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely.affinity import affine_transform
from shapely.geometry import LineString, Polygon
from shapely.ops import nearest_points
from ground_patterns import Front
from turtleback import Arch, BY_METHOD


def parts(shape):
    if shape.geom_type=="Polygon":
        if shape.area>0:
            yield shape
    else:
        for part in getattr(shape,"geoms",()):
            yield from parts(part)


@dataclass
class PlantingSpace:
    bed: str
    polygon: object
    method: str
    axis: np.ndarray
    front: np.ndarray
    outline: object
    stations: list
    arches: list = field(default_factory=list)
    curve_edges: dict = field(default_factory=dict)
    crown_domain: object = None


def build_space(bed, poly, method, frontage, expected, settings, scale, rng, arch_variant="auto"):
    corners=np.asarray(poly.minimum_rotated_rectangle.exterior.coords)[:4]
    sides=np.roll(corners,-1,axis=0)-corners
    lengths=np.linalg.norm(sides,axis=1)
    axis=sides[lengths.argmax()]/lengths.max()
    if axis[0]<-1e-10 or (abs(axis[0])<=1e-10 and axis[1]<0):
        axis=-axis
    front=np.array([-axis[1],axis[0]])
    center=poly.representative_point()
    origin=np.array(center.coords[0])
    if frontage is not None:
        near=nearest_points(center,frontage)[1]
        if np.dot(np.array(near.coords[0])-origin,front)<0:
            front=-front
    local=affine_transform(poly,[*axis,*front,-axis@origin,-front@origin])
    u0,v0,u1,v1=local.bounds
    length,width=u1-u0,v1-v0
    rhythm=settings["grove_scale_m"]*scale
    if method=="auto":
        method="ribbon" if length>4.5*width else ("island" if length<rhythm*1.25 else "drift")

    def cross_section(u):
        cross=local.intersection(LineString([(u,v0-width),(u,v1+width)]))
        intervals=[g for g in shapely.get_parts(cross) if g.geom_type=="LineString" and g.length>0]
        if not intervals:
            return None
        lo,hi=max(intervals,key=lambda g:g.length).bounds[1::2]
        return lo,hi

    us=np.linspace(u0+length*.0001,u1-length*.0001,min(97,max(13,math.ceil(length/rhythm*9))))
    sections=[(u,*span) for u in us if (span:=cross_section(u)) is not None]
    if not sections:
        sections=[((u0+u1)/2,v0,v1)]
    stations_u,backs,fronts=np.asarray(sections).T
    def smooth(a):
        return np.convolve(np.pad(a,2,mode="edge"),[1/9,2/9,3/9,2/9,1/9],mode="valid")
    backs,fronts=smooth(backs),smooth(fronts)
    def baseline(u,depth):
        lo=np.interp(u,stations_u,backs)
        return lo+depth*(np.interp(u,stations_u,fronts)-lo)

    mass_count=1 if method=="ribbon" else min(12,max(1,round(length/(2.4*rhythm))))
    if method=="island":
        mass_count=2 if length>rhythm*1.4 else 1
    widths=rng.uniform(.78,1.22,size=mass_count)
    if method=="island" and mass_count==2:
        widths[:]=[1.45,.70]
    edges=u0+length*np.r_[0,np.cumsum(widths)/widths.sum()]
    mass_shapes=[]
    arches=[]
    stations=[]
    circle=np.linspace(0,math.tau,96,endpoint=False)
    cos,sin=np.cos(circle),np.sin(circle)
    for i,(a,b) in enumerate(zip(edges,edges[1:])):
        span=b-a
        mid=(a+b)/2
        sign=1 if i%2==0 else -1
        depth=.46 if method=="ribbon" else (.50 if method=="island" else rng.uniform(.14,.29))
        if settings.get("ground_form")=="turtleback":
            variant=BY_METHOD[method] if arch_variant=="auto" else arch_variant
            interval=cross_section(mid)
            if interval:
                lo,hi=interval
                at=origin+mid*axis+(lo+depth*(hi-lo))*front
                breadth=hi-lo
            else:
                at=origin
                breadth=width
            delta=span*.16
            slope=(baseline(mid+delta,depth)-baseline(mid-delta,depth))/(2*delta)
            tangent=axis+np.clip(slope,-1.5,1.5)*front
            tangent/=np.linalg.norm(tangent)
            normal=front*(axis@tangent)-axis*(front@tangent)
            arches.append(Arch.at(variant,at,sign*span*tangent,
                                  breadth*.86*settings["arch_rise"]*normal,min(.004*scale,.01)))
        else:
            half=span*({"ribbon":.61,"drift":.56,"island":.42}[method])
            u=mid+half*cos
            local_width=np.interp(u,stations_u,fronts)-np.interp(u,stations_u,backs)
            bend=sign*(cos*cos-.3)*min(half*.17,width*.14)
            thickness=local_width*({"ribbon":.27,"drift":.36,"island":.30}[method])
            v=baseline(u,depth)+bend+thickness*sin*(1+.23*sign*cos-.12*sin)
            outline=Polygon(origin+u[:,None]*axis+v[:,None]*front)
            mass_shapes.extend(parts(shapely.make_valid(outline)))

        population=expected*span/length
        spacing=(settings["tiers"]["mid"]["crown_m"]+settings["gap_m"])*scale
        if method=="ribbon":
            num=min(max(1,round(population)),max(1,int(span/spacing)))
        else:
            num=max(1,round(population/(5.5 if method=="drift" else 4)))
        rows=min(num,max(1,round(math.sqrt(num*min(width/span,1))*.7)))
        cols=math.ceil(num/rows)
        for j in range(num):
            col,row=divmod(j,rows)
            along=(col+.5)/cols
            if method!="ribbon":
                along=np.clip(along+rng.uniform(-.16,.16)/cols,.07,.93)
            u_pos=a+span*along
            interval=cross_section(u_pos)
            if interval is None:
                continue
            lo,hi=interval
            row_depth=depth if rows==1 else .12+.67*((row+.5)/rows)
            if method!="ribbon":
                row_depth+=rng.uniform(-.045,.045)
            v_pos=lo+np.clip(row_depth,.08,.92)*(hi-lo)
            delta=min(rhythm*.13,span*.12)
            slope=(baseline(u_pos+delta,depth)-baseline(u_pos-delta,depth))/(2*delta)
            tangent=axis+np.clip(slope,-1.6,1.6)*front
            tangent=tangent/np.linalg.norm(tangent)
            normal=front-axis*(tangent@front)/max(.01,tangent@axis)
            normal=normal/np.linalg.norm(normal)
            stations.append((origin+u_pos*axis+v_pos*front,tangent,normal,sign if j%2==0 else -sign))
    if not stations:
        stations.append((origin,axis,front,1))
    return PlantingSpace(bed,poly,method,axis,front,shapely.union_all(mass_shapes),stations,arches)


class CrownTargets:
    def __init__(self, spaces, tier, settings, scale):
        self.indices=[]
        self.group_ids=[]
        self.ideal=[]
        self.owners=[]
        self.ids=[]
        distance=(settings["tiers"]["high"]["crown_m"]/2+settings["tiers"][tier]["crown_m"]/2+
                  settings["gap_m"])*scale
        group=0
        for owner,space in enumerate(spaces):
            centers,ids=[],[]
            for center,tangent,normal,sign in space.stations:
                if tier=="high" or space.method=="ribbon":
                    points=[center]
                elif tier=="mid":
                    points=[center+distance*(sign*.82*tangent+.64*normal),
                            center-distance*(sign*1.12*tangent+.15*normal)]
                else:
                    points=[center+distance*(1.26*normal-sign*.38*tangent),
                            center+distance*(1.08*normal+sign*1.22*tangent)]
                centers.extend(points)
                ids.extend([group]*len(points))
                group+=1
            self.indices.append(shapely.STRtree(shapely.points(centers)))
            self.group_ids.append(np.asarray(ids))
            self.ideal.extend(centers)
            self.owners.extend([owner]*len(centers))
            self.ids.extend(ids)
        self.ideal=np.asarray(self.ideal).reshape(-1,2)
        self.owners=np.asarray(self.owners,dtype=int)

    def nearest(self,xy,owners):
        distances=np.zeros(len(xy))
        groups=np.zeros(len(xy),dtype=int)
        points=shapely.points(xy)
        for owner in np.unique(owners):
            mask=owners==owner
            index=self.indices[owner]
            idx=index.nearest(points[mask])
            groups[mask]=self.group_ids[owner][idx]
            distances[mask]=shapely.distance(points[mask],index.geometries[idx])
        return distances,groups


def transverse_partition(poly, area, axis, edge_index=None):
    """A single gently bowed cross-seam joins two drifts edge to edge."""
    if area>=poly.area:
        return poly,Polygon()
    normal=np.array([-axis[1],axis[0]])
    depth = np.ptp(shapely.get_coordinates(poly) @ normal)
    section = Front(poly, normal, axis, "cap", min(.01, depth/2500), amplitude=.86)
    return section.cut(poly, area/poly.area, edge_index)


def ground_masses(spaces,fraction,minimum):
    total=sum(s.polygon.area for s in spaces)
    target=total*fraction
    if target==0:
        return []
    if fraction==1:
        return [(s,s.polygon) for s in spaces]
    usable=[s for s in spaces if s.polygon.area*fraction>=minimum]
    if sum(s.polygon.area for s in usable)<target:
        usable=list(spaces)
    ratio=target/sum(s.polygon.area for s in usable)
    result=[]
    for s in usable:
        poly=s.polygon
        wanted=poly.area*ratio
        if s.arches:
            def clipped(level):
                return shapely.union_all([a.polygon(level) for a in s.arches]).intersection(poly)
            lo,hi=0.,1.
            while clipped(hi).area<wanted and hi<2**24:
                hi*=2
        else:
            def clipped(level):
                return s.outline.buffer(level,quad_segs=10).intersection(poly)
            hi=math.hypot(*(np.asarray(poly.bounds[2:])-poly.bounds[:2]))
            lo=-hi
        keep=poly
        accepted=None
        threshold=min(minimum,wanted)
        for _ in range(24):
            d=(lo+hi)/2
            pieces=[p for p in parts(clipped(d)) if p.area>=threshold]
            area=sum(p.area for p in pieces)
            if area<wanted:
                lo=d
            else:
                hi=d
                keep=shapely.union_all(pieces)
                accepted=d
            if area>=wanted and area-wanted<=max(.000001,poly.area*1e-7):
                break
        if keep.area-wanted>max(.00001,poly.area*1e-5):
            keep,_=transverse_partition(keep,wanted,s.axis)
        if accepted is not None:
            for arch in s.arches:
                arch.index_edges(accepted,s.curve_edges)
        result.extend((s,p) for p in parts(keep))
    return result


def assign_ground_species(masses, weights, minimum):
    """Assign whole masses first. Put a necessary seam where there is room for both planting drifts."""
    if not masses:
        return []
    available=sorted(masses,key=lambda pair:-pair[1].area)
    total=sum(poly.area for _,poly in available)
    names=sorted(weights,key=weights.get)
    epsilon=total*1e-9
    result=[]
    for name in names[:-1]:
        target=total*weights[name]/sum(weights.values())
        spare=[]
        for s,p in available:
            remainder=target-p.area
            if abs(remainder)<=epsilon or remainder>=minimum and remainder>=0:
                result.append((s,name,p))
                target=remainder
            else:
                spare.append((s,p))
        available=spare
        while target>epsilon and available:
            i=min(range(len(available)),key=lambda j:(available[j][1].area<target,
                  available[j][1].area-target<minimum,abs(available[j][1].area-2*target)))
            s,p=available.pop(i)
            if p.area<=target+epsilon:
                result.append((s,name,p))
                target-=p.area
                continue
            def rank(shapes):
                areas=[q.area for shape in shapes for q in parts(shape)]
                return sum(a<minimum for a in areas),len(areas)
            axis=s.axis
            pair=transverse_partition(p,target,axis)
            if rank(pair)>(0,2):
                for trial in (-s.axis,s.front,-s.front):
                    other=transverse_partition(p,target,trial)
                    if rank(other)<rank(pair):
                        axis,pair=trial,other
                    if rank(pair)==(0,2):
                        break
            left,right=transverse_partition(p,target,axis,s.curve_edges)
            result.extend((s,name,q) for q in parts(left))
            available.extend((s,q) for q in parts(right))
            target-=left.area
            break
    result.extend((s,names[-1],p) for s,p in available)
    return result

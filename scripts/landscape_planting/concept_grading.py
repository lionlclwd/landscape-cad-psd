"""Generate a relative design surface, smooth contour curves and new planting from a metric parcel."""
import math
import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import linemerge, unary_union

from .turtleback import Arch, native_knots, value


def pieces(geometry, kind):
    if geometry.geom_type == kind and not geometry.is_empty:
        yield geometry
    for member in getattr(geometry, "geoms", ()):
        yield from pieces(member, kind)


class Parcel:
    def __init__(self, polygon):
        if polygon.geom_type!="Polygon" or not polygon.is_valid or polygon.area<=0:
            raise ValueError("Supply one valid metric planting parcel with its exclusions")
        self.shape=polygon
        self.origin=np.array(polygon.centroid.coords[0])
        sides=np.diff(np.asarray(polygon.minimum_rotated_rectangle.exterior.coords),axis=0)
        axis=sides[np.linalg.norm(sides,axis=1).argmax()]
        axis=axis/np.linalg.norm(axis)
        self.along=axis if axis[1]>0 or (axis[1]==0 and axis[0]>=0) else -axis
        self.across=np.array([self.along[1],-self.along[0]])
        vertices=np.asarray(polygon.exterior.coords)[:-1]
        uv=self.uv(vertices)
        self.low=uv.min(axis=0)
        self.span=np.ptp(uv,axis=0)
        self.foot=vertices[uv[:,0].argmin()]

    def uv(self, xy):
        return (np.asarray(xy)-self.origin)@np.column_stack([self.along,self.across])

    def at(self, station, fraction):
        u=self.low[0]+station*self.span[0]
        center=self.origin+u*self.along
        v0=self.low[1]-1
        v1=v0+self.span[1]+2
        section=LineString([center+v*self.across for v in (v0,v1)]).intersection(self.shape)
        lines=list(pieces(section,"LineString"))
        if not lines:
            raise ValueError("Station misses the developable parcel")
        line=max(lines,key=lambda p:p.length)
        return np.asarray(line.interpolate(fraction,normalized=True).coords[0])


class Grade:
    def __init__(self, parcel, profile):
        self.parcel=parcel
        self.base=profile["grade"]
        self.correction=None
        self.datum_shift=0.
        self.hills=[]
        for s,t,length,width,rise,tilt,bend in profile["hills"]:
            u,v=parcel.uv(parcel.at(s,t))
            self.hills.append((u,v,length*parcel.span[0],width*parcel.span[1],rise,tilt,bend))

    def z(self,xy):
        u,v=np.moveaxis(self.parcel.uv(xy),-1,0)
        run=u-self.parcel.low[0]
        bump=np.zeros_like(u)
        for origin,offset,long,wide,rise,tilt,bend in self.hills:
            du=(u-origin)/long
            dv=(v-offset-tilt*(u-origin))/wide-bend*du**2/(1+du**2)
            bump+=rise*np.exp(-.5*(du**2+dv**2))
        gate=-np.expm1(-(run/(.09*self.parcel.span[0]))**2)
        height=self.base*run+gate*bump
        if self.correction is not None:
            origin,step,offset=self.correction
            pos=(np.asarray(xy)-origin)/step
            col,row=np.moveaxis(pos,-1,0)
            col=np.clip(col,0,offset.shape[1]-1.000001)
            row=np.clip(row,0,offset.shape[0]-1.000001)
            j,i=col.astype(int),row.astype(int)
            fx,fy=col-j,row-i
            height=height+(1-fy)*((1-fx)*offset[i,j]+fx*offset[i,j+1])+fy*((1-fx)*offset[i+1,j]+fx*offset[i+1,j+1])
        return height-self.datum_shift

    def gradient(self,xy):
        xy=np.asarray(xy)
        h=.02
        return np.stack([(self.z(xy+d)-self.z(xy-d))/(2*h) for d in (np.array([h,0]),np.array([0,h]))],axis=-1)

    def grade_drainage(self, beds, step=.40, outlets=()):
        """Find descending D8 paths to the outer edge. Excluded islands cannot receive runoff."""
        import heapq
        self.correction = None
        self.datum_shift = 0.
        domain = self.parcel.shape
        x0, y0, x1, y1 = domain.bounds
        if not math.isfinite(step) or step <= 0:
            raise ValueError("网格间距须为正数")
        rows = math.ceil((y1-y0)/step)+5
        cols = math.ceil((x1-x0)/step)+5
        if rows*cols > 650000:
            raise ValueError("单区网格超过 65 万格，请按排水分区处理或调大 --grid")
        origin = np.array([x0-2*step, y0-2*step])
        xx, yy = np.meshgrid(origin[0]+step*np.arange(cols), origin[1]+step*np.arange(rows))
        xy = np.stack([xx, yy], axis=-1)
        net = shapely.contains_xy(domain, xx, yy).ravel()
        ix = np.flatnonzero(net)
        if not len(ix):
            raise ValueError("网格内无种植单元，请减小 --grid")
        raw = self.z(xy).ravel()
        in_outer = shapely.contains_xy(Polygon(domain.exterior), xx, yy).ravel()
        shrub = shapely.contains_xy(unary_union([b['shape'] for b in beds]), xx, yy).ravel()[ix]
        offsets = np.array([[-1,-1],[-1,0],[-1,1],[0,-1],[0,1],[1,-1],[1,0],[1,1]])
        length = step*np.linalg.norm(offsets, axis=1)
        delta = offsets[:, 0]*cols+offsets[:, 1]
        near = ix[:, None]+delta
        legal = (net | ~in_outer)[near]
        coords = xy.reshape(-1,2)
        fringe = ~shapely.contains_xy(domain.buffer(-step*1.42), coords[ix,0],coords[ix,1])
        edges = shapely.linestrings(np.stack([np.broadcast_to(coords[ix[fringe],None],near[fringe].shape+(2,)),coords[near[fringe]]],axis=2))
        legal[fringe] &= ~net[near[fringe]] | shapely.covers(domain, edges)
        for ring in domain.interiors:
            legal[fringe] &= ~shapely.intersects(Polygon(ring), edges)
        if len(outlets):
            receivers = shapely.union_all([Point(p).buffer(step*1.5) for p in outlets])
            legal[fringe] &= net[near[fringe]] | shapely.intersects(receivers, edges)
        target = np.where(shrub, .005, .01)
        rise = (target[:,None]+.0002)*length
        lower = legal & (raw[near]<raw[ix,None])
        final = raw.copy()
        converged = False
        if lower.any(axis=1).all():
            for _ in range(16):
                best = np.where(lower,final[near]+rise,np.inf).min(axis=1)
                revised = np.maximum(raw[ix], best)
                if np.array_equal(revised, final[ix]):
                    converged = True
                    break
                final[ix] = revised
        if not converged:
            # A prescribed outlet or an island can interrupt the original downhill graph.
            # Propagate the least feasible height inward from each legal boundary exit.
            pos = np.full(raw.shape,-1,dtype=int)
            pos[ix] = np.arange(len(ix))
            exit_cost = np.where(legal & ~net[near],raw[near]+rise,np.inf).min(axis=1)
            final[ix] = np.maximum(raw[ix],exit_cost)
            queue = [(float(final[i]),i) for i in ix[np.isfinite(final[ix])]]
            heapq.heapify(queue)
            while queue:
                height, i = heapq.heappop(queue)
                if height != final[i]:
                    continue
                for direction,j in enumerate(i+delta):
                    idx = pos[j]
                    reverse = 7-direction
                    if idx>=0 and legal[idx,reverse]:
                        proposal = max(raw[j],height+rise[idx,reverse])
                        if proposal<final[j]:
                            final[j] = proposal
                            heapq.heappush(queue,(proposal,j))
            if not np.isfinite(final[ix]).all():
                raise ValueError("存在未接通出口的网格，请核可排水外缘、内孔和网格间距")
        descent = np.where(legal,(final[ix,None]-final[near])/length,-np.inf)
        route = np.argmax(descent,axis=1)
        slope = descent[np.arange(len(ix)),route]
        if np.any(slope+1e-9 < target):
            raise ValueError("排水路径坡度不足")
        # Every verified edge strictly descends on a finite graph, hence ends at a legal external cell.
        adjustment = (final-raw).reshape(rows,cols)
        self.correction = origin,step,adjustment
        self.datum_shift = float(self.z(self.parcel.foot))
        return dict(step_m=step,min_route_grade_percent={k:float(slope[m].min()*100) for k,m in
                    [('lawn',~shrub),('planting',shrub)] if m.any()}, verified_nodes=len(ix),
                    edge_exits=int((~net[near[np.arange(len(ix)),route]]).sum()),
                    max_local_adjustment_m=float(adjustment.max()), prescribed_outlets=len(outlets))


def curve_samples(knots,closed,step=.18):
    segments=[]
    pts=np.asarray(knots).reshape(-1,3,2)
    for i in range(len(pts) if closed else len(pts)-1):
        _,a,b=pts[i]
        c,d,_=pts[(i+1)%len(pts)]
        n=max(3,math.ceil((np.linalg.norm(b-a)+np.linalg.norm(c-b)+np.linalg.norm(d-c))/step))
        segments.append(value([a,b,c,d],np.arange(n)[:,None]/n))
    return np.vstack([*segments,pts[0 if closed else -1,1]])


def contour_curve(line,level,grade,domain):
    closed=line.is_ring
    for spacing in (1.6,.8,.4,.2,.1,.05):
        count=max(4 if closed else 1,math.ceil(line.length/spacing))
        ds=np.linspace(0,line.length,count+1)
        if closed:
            ds=ds[:-1]
        anchors=shapely.get_coordinates(shapely.line_interpolate_point(line,ds))
        grad=grade.gradient(anchors)
        direction=np.column_stack([-grad[:,1],grad[:,0]])
        norm=np.linalg.norm(direction,axis=1)
        chord=np.roll(anchors,-1,axis=0)-np.roll(anchors,1,axis=0)
        if not closed:
            chord[0]=anchors[1]-anchors[0]
            chord[-1]=anchors[-1]-anchors[-2]
        tangent=np.where((norm>1e-9)[:,None],direction/np.maximum(norm,1e-12)[:,None],
                         chord/np.maximum(np.linalg.norm(chord,axis=1),1e-12)[:,None])
        tangent*=np.where((tangent*chord).sum(axis=1)>=0,1.,-1.)[:,None]
        lengths=np.linalg.norm(np.roll(anchors,-1,axis=0)-anchors,axis=1)
        if not closed:
            lengths[-1]=0
        controls=np.stack([anchors-tangent*np.roll(lengths,1)[:,None]/3,anchors,
                           anchors+tangent*lengths[:,None]/3],axis=1)
        knots=controls.reshape(-1,6).tolist()
        sampled=curve_samples(knots,closed,step=min(.18,spacing/3))
        shape=LineString(sampled)
        error=float(np.max(np.abs(grade.z(sampled)-level)))
        if shape.is_simple and error<=.003 and domain.buffer(.001).covers(shape):
            return dict(z_m=level,xy=sampled.tolist(),knots=knots,closed=closed,z_error_m=error)
    raise ValueError(f"Contour fit exceeds grading tolerance at {level:g} m")


def contours(grade,interval,step=.4):
    if not np.isfinite([interval,step]).all() or min(interval,step)<=0:
        raise ValueError("Supply a positive contour interval and mesh spacing")
    domain=grade.parcel.shape
    x0,y0,x1,y1=domain.bounds
    x=np.arange(x0-step,x1+2*step,step)
    y=np.arange(y0-step,y1+2*step,step)
    xx,yy=np.meshgrid(x,y)
    grid=np.stack([xx,yy],axis=-1)
    field=grade.z(grid)
    mask=shapely.contains_xy(domain,xx,yy)
    boundary=np.asarray(domain.exterior.coords)
    check=np.concatenate([grid[mask],boundary])
    zcheck=grade.z(check)
    imax=int(np.argmax(zcheck))
    metrics=dict(max_z_m=float(zcheck[imax]),peak=check[imax].tolist(),min_z_m=float(zcheck.min()),
                 max_slope_percent=float(np.linalg.norm(grade.gradient(check),axis=1).max()*100))
    # A local depression needs a spill or an explicitly designed receiving basin.
    inner=field[1:-1,1:-1]
    lows=mask[1:-1,1:-1].copy()
    for r,c in ((0,0),(0,1),(0,2),(1,0),(1,2),(2,0),(2,1),(2,2)):
        lows&=(inner<field[r:r+inner.shape[0],c:c+inner.shape[1]]) & mask[r:r+inner.shape[0],c:c+inner.shape[1]]
    metrics["interior_grid_depressions"]=int(lows.sum())
    cells=np.arange(xx.size).reshape(xx.shape)
    a,b,c,d=(v.ravel() for v in (cells[:-1,:-1],cells[:-1,1:],cells[1:,1:],cells[1:,:-1]))
    tri=np.vstack([np.column_stack([a,b,c]),np.column_stack([c,d,a])])
    xyz=grid.reshape(-1,2)
    z=field.ravel()[tri]
    result=[]
    cell_low,cell_high=z.min(axis=1),z.max(axis=1)
    for k in range(math.floor(metrics["min_z_m"]/interval)+1,math.floor(metrics["max_z_m"]/interval)+1):
        level=round(k*interval,8)
        active=(cell_low<level)&(cell_high>=level)
        nodes=tri[active]
        values=z[active]
        following=np.roll(values,-1,axis=1)
        rows,edges=np.nonzero((values>=level)!=(following>=level))
        nxt=(edges+1)%3
        frac=(level-values[rows,edges])/(following[rows,edges]-values[rows,edges])
        hits=xyz[nodes[rows,edges]]+(xyz[nodes[rows,nxt]]-xyz[nodes[rows,edges]])*frac[:,None]
        seg=hits.round(7).reshape(-1,2,2)
        seg=seg[np.linalg.norm(seg[:,1]-seg[:,0],axis=1)>1e-7]
        if not len(seg):
            continue
        merged=unary_union(shapely.linestrings(seg))
        if merged.geom_type!="LineString":
            merged=linemerge(merged)
        for line in pieces(merged.intersection(domain),"LineString"):
            if line.length>.002:
                result.append(contour_curve(line,level,grade,domain))
    lines=[LineString(c["xy"]) for c in result]
    tree=shapely.STRtree(lines)
    for i,line in enumerate(lines):
        for j in tree.query(line,predicate="intersects"):
            if i<j and result[i]["z_m"]!=result[j]["z_m"]:
                raise ValueError("Different proposed contour elevations cross")
    return result,metrics


def understory(parcel,profile):
    rows=[]
    taken=Polygon()
    for i,(u,v,length,width,angle,variant,species,trees) in enumerate(profile["beds"],1):
        angle=math.radians(angle)
        long=parcel.along*math.cos(angle)+parcel.across*math.sin(angle)
        cross=parcel.across*math.cos(angle)-parcel.along*math.sin(angle)
        # A mown gap separates freestanding drifts. Shift or shorten the next drift
        # before clipping to the site so its returning shoulder keeps its tangent.
        center=parcel.at(u,v)
        candidates=[]
        for factor in (1.,.94,.88,.80,.72):
            for du,dv in ((0,0),(.035,0),(-.035,0),(0,.09),(0,-.09),(.065,0),(-.065,0),
                          (.04,.10),(-.04,-.10),(-.04,.10),(.04,-.10)):
                at=parcel.at(np.clip(u+du,.04,.96),np.clip(v+dv,.06,.94))
                arc=Arch.at(variant,at,long*length*factor,cross*width*factor,.009)
                raw=arc.polygon(1).intersection(parcel.shape)
                polygons=sorted(pieces(raw,"Polygon"),key=lambda q:-q.area)
                if polygons and polygons[0].area>=8 and (taken.is_empty or polygons[0].distance(taken)>=profile.get("bed_gap_m",1.2)):
                    merit=(1-factor)*20+np.linalg.norm(at-center)*.7
                    candidates.append((merit,arc,at,polygons[0]))
                if candidates and candidates[-1][0]==0:
                    break
            if candidates and min(a[0] for a in candidates)<(1-factor)*20+.01:
                break
        if not candidates:
            raise ValueError(f"Reposition understory drift {i} to maintain its free curve")
        _,arch,center,shape=min(candidates,key=lambda q:q[0])
        edges={}
        arch.index_edges(1,edges)
        taken=taken.union(shape)
        controls=[native_knots(ring,edges) for ring in (shape.exterior,*shape.interiors)]
        rows.append(dict(id=f"G{i}",species=species,trees=trees,anchor=center.tolist(),shape=shape,knots=controls,
                         along=long,across=cross,edge_index=edges))
    return rows


class PlantingCapacityError(ValueError):
    pass


def place_trees(parcel,grade,beds,stock,seed,retained=(),edge_gap=.45,crown_gap=.50):
    for attempt in range(8):
        try:
            return _place_trees(parcel,grade,beds,stock,seed+attempt,retained,edge_gap,crown_gap,attempt)
        except PlantingCapacityError:
            if attempt == 7:
                raise


def _place_trees(parcel,grade,beds,stock,seed,retained,edge_gap,crown_gap,attempt):
    rng=np.random.default_rng(seed)
    result=[]
    occupied=[(*r["xy"],r["diameter_m"]/2) for r in retained]
    setbacks={}
    active = [bed for bed in beds if bed["trees"]]
    if attempt:
        def room(bed):
            radii = [stock[n]["crown_m"]/2 for n in bed["trees"]]
            inside = bed["shape"].intersection(parcel.shape.buffer(-max(radii)-edge_gap))
            return inside.area/sum(r*r for r in radii)
        active.sort(key=room)
    for bed in active:
        if not bed["trees"]:
            continue
        polygon=bed["shape"]
        x0,y0,x1,y1=polygon.bounds
        sample=rng.uniform((x0,y0),(x1,y1),size=(8000,2))
        sample=sample[shapely.contains_xy(polygon,sample[:,0],sample[:,1])]
        if not len(sample):
            raise ValueError("No plantable ground in "+bed["id"])
        z=grade.z(sample)
        rank=(z-z.min())/max(.01,float(np.ptp(z)))
        dist=np.linalg.norm(sample-np.asarray(bed["anchor"]),axis=1)/math.sqrt(polygon.area)
        names = sorted(bed["trees"], key=lambda name:-stock[name]["crown_m"]) if attempt else bed["trees"]
        for name in names:
            species=stock[name]
            r=species["crown_m"]/2
            if r not in setbacks:
                setbacks[r]=parcel.shape.buffer(-(r+edge_gap),quad_segs=32)
            safe=setbacks[r]
            ok=shapely.contains_xy(safe,sample[:,0],sample[:,1])
            near=np.full(len(sample),12.)
            for cx,cy,rr in occupied:
                gap=np.hypot(sample[:,0]-cx,sample[:,1]-cy)-r-rr
                ok&=gap>=crown_gap
                near=np.minimum(near,gap)
            if not ok.any():
                raise PlantingCapacityError(f"Planting capacity at {bed['id']} for {name}")
            target=.76 if species["height_m"]>=8 else .33
            score=.9*np.abs(rank-target)+.9*dist+.10*np.abs(near-1.9)+rng.random(len(sample))*.30
            if attempt:
                # Space the largest crowns first. Leave the interior available for smaller stock.
                score -= .24*np.minimum(near,8.) + rng.random(len(sample))*.55
            idx=int(np.argmin(np.where(ok,score,np.inf)))
            p=sample[idx].tolist()
            occupied.append((*p,r))
            result.append(dict(id=f"T{len(result)+1:03}",xy=p,species=name,bed=bed["id"],z_m=float(z[idx]),**species))
    return result

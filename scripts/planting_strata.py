"""Partition planting drifts along shared cubic curves and place measured understory crowns."""
import math
from itertools import accumulate

import numpy as np
import shapely
from shapely.geometry import LineString, MultiPoint, Point, Polygon
from shapely.ops import unary_union

from concept_grading import pieces
from ground_patterns import Front, common_lines, merge_fragments, partition
from turtleback import NodedCurves, native_knots, subdivisions, value, velocity


def distribute(total, weights):
    if type(total) is not int or total < 0:
        raise ValueError("株数须为非负整数")
    w = np.asarray(weights, dtype=float)
    if not np.isfinite(w).all() or w.min() < 0 or w.sum() <= 0:
        raise ValueError("无可用的面积或株数权重")
    quotas = w * total / w.sum()
    counts = np.floor(quotas).astype(int)
    for i in np.argsort(counts - quotas, kind="stable")[:total-int(counts.sum())]:
        counts[i] += 1
    return counts.tolist()


def cut_knots(line, curve, samples, ts):
    """A monotone longitudinal coordinate gives the parameters of both trimmed ends."""
    # All x controls are equally spaced along the bed axis, even on a bent dividing line.
    first, last = np.array([line.coords[0], line.coords[-1]])
    chord = LineString(samples)
    distances = np.r_[0., np.cumsum(np.linalg.norm(np.diff(samples, axis=0), axis=1))]
    a, b = np.interp([chord.project(Point(first)), chord.project(Point(last))], distances, ts)
    dt = (b-a)/3
    return [np.r_[first, first, first+velocity(curve,a)*dt].tolist(),
            np.r_[last-velocity(curve,b)*dt, last, last].tolist()]


def split_beds(parcel, beds, library, composition, mode, viewpoint=None, by_bed=None, scenes=None, pattern=None):
    scenes=scenes or {}
    grass = parcel.shape.difference(unary_union([b["shape"] for b in beds]))
    view = np.asarray(viewpoint if viewpoint is not None else grass.representative_point().coords[0])
    zones, joints = [], []
    for number,bed in enumerate(beds,1):
        shape, center = bed["shape"], np.asarray(bed["anchor"])
        along, across = bed["along"], bed["across"].copy()
        if np.dot(view-center,across)>0:
            across *= -1  # low edge is towards the opening or the supplied viewpoint.
        mix = (by_bed or {}).get(bed["id"],mode) if mode=="plan" else mode
        if mix=="plan":
            mix = "flower" if number in composition["flower_beds"] else "woodland"
            if "island" in scenes and composition["flower_beds"][:1]==[number]:
                mix="island"
        if mix in scenes:
            bed["back"]=across
            bed["scene"]=mix
            palette = scenes[mix]
            minimum = composition.get("min_patch_m2",2.)
            patches, seams = island_patches(bed, palette, number, along, across, minimum)
            zones.extend(patches)
            joints.extend(seams)
            continue
        if mix=="single":
            if bed["species"] not in {v["species"] for values in library.values() for v in values}:
                raise ValueError("单品种地被缺少高度规格 "+bed["species"])
            plant = next(v for values in library.values() for v in values if v["species"]==bed["species"])
            recipe = [dict(plant,share=1.)]
        else:
            recipe = library[mix]
        shares = [r["share"] for r in recipe]
        heights = [r["height_m"] for r in recipe]
        if not shares or not np.isfinite(shares+heights).all() or min(shares+heights)<=0 or heights!=sorted(heights) or abs(sum(shares)-1)>1e-6:
            raise ValueError(f"{mix} 的正面积占比须合计 1，株高从观赏前缘往后排列")
        minimum = min(composition.get("min_patch_m2", 2.),shape.area*min(shares)*.5)
        if pattern and len(recipe)>1:
            bed.update(back=across, ground_pattern=pattern)
            index = bed["edge_index"]
            rows = [(dict(row, tier=i), row["share"]) for i, row in enumerate(recipe, 1)]
            faces = partition(shape, rows, along, -across, pattern, .0015, index, minimum)
            seams, edges = common_lines(faces, index)
            for j,(row,p) in enumerate(faces,1):
                zones.append(dict(row,id=f"{bed['id']}.{j}",bed=bed["id"],mix=mix,shape=p,
                                  target_share=row["share"],share=p.area/shape.area,
                                  knots=[native_knots(r,edges) for r in (p.exterior,*p.interiors)]))
            joints.extend(dict(s, bed=bed["id"]) for s in seams)
            continue
        for angle,amplitude in ((0,1),(0,.65),(0,.3),(12,.70),(-12,.70),(25,.45),(-25,.45),(0,0)):
            rad = math.radians(angle)
            axis = along*math.cos(rad)+across*math.sin(rad)
            back = across*math.cos(rad)-along*math.sin(rad)
            result = partition_bed(bed,recipe,mix,number,axis,back,minimum,amplitude)
            if result is not None:
                bed["back"] = back
                zones.extend(result[0])
                joints.extend(result[1])
                break
        else:
            raise ValueError(f"{bed['id']} 分带有碎块，请调整观赏面、占比或最小片植面积")
    return zones,joints


def flower_drifts(bed, palette, along, back, minimum):
    """Make a wavy shared spine and alternate short, deep returns along its two sides."""
    shape = bed["shape"]
    edge_index = dict(bed["edge_index"])
    seams = []
    tolerance = .0005

    junctions = []

    def cut(parent, share, axis, normal, kind, station=.5, amplitude=1.):
        # A clipped hook or an exclusion can interrupt one seam. Prefer the trial with
        # complete patches, but keep every clipped component and all of its area.
        best = None
        limit = min(minimum, parent.area * min(share, 1-share) * .5)
        oblique = {"cap": 16., "return": 28.}.get(kind, 0.) * (-1 if station > .5 else 1)
        trials = ((amplitude, oblique), (amplitude, 0.), (amplitude, -oblique),
                  (amplitude*.55, 0.), (0., 0.))
        for strength, tilt in trials if amplitude else ((0., 0.),):
            local_index = {}
            cut_kind = kind if strength else "straight"
            angle = math.radians(tilt)
            tangent = axis * math.cos(angle) + normal * math.sin(angle)
            depth = normal * math.cos(angle) - axis * math.sin(angle)
            front = Front(parent, tangent, depth, cut_kind, tolerance, phase=station, amplitude=strength)
            left, right = front.cut(parent, share, local_index, record_seam=True)
            pieces_left, pieces_right = (list(pieces(part, "Polygon")) for part in (left, right))
            lines = list(pieces(front.seam, "LineString"))
            points = MultiPoint([p for line in lines for p in (line.coords[0], line.coords[-1])])
            spacing = min(.72, .10 * math.sqrt(parent.area))
            close = bool(junctions and points.distance(MultiPoint(junctions)) < spacing)
            score = (sum(part.area < limit for part in pieces_left + pieces_right),
                     len(pieces_left + pieces_right), close)
            if best is None or score < best[0]:
                best = score, left, right, local_index, lines
            if score == (0, 2, False):
                break
        _, left, right, local_index, lines = best
        edge_index.update(local_index)
        for line in lines:
            if line.length > 1e-7:
                seams.append(line)
                junctions.extend((line.coords[0], line.coords[-1]))
        return left, right

    def strips(parent, entries, axis, normal, curved):
        result = []
        remaining_weight = sum(w for _, _, w in entries)
        for i, (name, group, weight) in enumerate(entries):
            if i + 1 == len(entries):
                patch = parent
            else:
                patch, parent = cut(parent, weight/remaining_weight, axis, normal, "return",
                                    station=.25 if i % 2 else .75, amplitude=curved)
                remaining_weight -= weight
            result.extend((name, group, p) for p in pieces(patch, "Polygon"))
        return result

    clusters = palette["clusters"]
    matrix_share = palette.get("matrix_share", .25)
    sizes = [c["position"][2] * c["position"][3] for c in clusters]
    if not 0 < matrix_share < 1 or not sizes or not all(math.isfinite(v) and v > 0 for v in sizes):
        raise ValueError("花境需有效的基底面积比与组团尺度")
    rows = []
    for i, (cluster, size) in enumerate(zip(clusters, sizes), 1):
        station, depth, span, _, tilt = cluster["position"]
        names, weights = cluster["species"], cluster["weights"]
        if (not names or len(weights) != len(names) or not all(w > 0 for w in weights)
                or not math.isclose(sum(weights), 1., abs_tol=1e-6)):
            raise ValueError("花团品种与正权重须一一对应且合计 1")
        # Adjacent stations overlap near their shoulders. Depth tilts the order
        # within equal-height materials while longitudinal station controls echoes.
        for j, (name, weight) in enumerate(zip(names, weights)):
            center = station + span * ((j+.5)/len(names)-.5) + tilt/180
            rows.append((name, f"C{i}", (1-matrix_share)*size/sum(sizes)*weight, center, depth))

    # The base species repeats at a rounded terminal and on the opposite shoulder.
    matrix = palette["matrix"]
    rows.sort(key=lambda row: (palette["plants"][row[0]]["height_m"], row[4], row[3]))
    split = min(range(1, len(rows)), key=lambda i: abs(sum(row[2] for row in rows[:i]) - .42)) if len(rows) > 1 else 1
    front_rows = [*rows[:split], (matrix, "matrix", .55*matrix_share, .64, 0.)]
    back_rows = rows[split:]
    front_rows.sort(key=lambda row: row[3])
    back_rows.sort(key=lambda row: row[3])
    # Repeated focal species should read as echoes along the bed. Give neighboring
    # repeats a companion between them when there is one in the same row.
    for row in (front_rows, back_rows):
        for i in range(1, len(row)-1):
            if row[i-1][0] == row[i][0] and row[i][0] != row[i+1][0]:
                row[i], row[i+1] = row[i+1], row[i]

    faces = []
    if formal := palette.get("formal_edge"):
        margin, shape = cut(shape, formal["share"], back, along, "straight", amplitude=0.)
        hedge = [(name, "edge", weight) for name, weight in zip(formal["species"], formal["weights"])]
        faces.extend(strips(margin, hedge, along, back, 0.))

    cap, shape = cut(shape, .45 * matrix_share, back, along, "cap", station=.75, amplitude=1.2)
    faces.extend((matrix, "matrix", p) for p in pieces(cap, "Polygon"))
    if not back_rows:
        back_rows = [front_rows.pop()]
    front_area = sum(row[2] for row in front_rows)
    depth_share = front_area / (front_area + sum(row[2] for row in back_rows))
    low, high = cut(shape, depth_share, along, back, "spine", station=clusters[0]["position"][1], amplitude=1.12)
    faces.extend(strips(low, [r[:3] for r in front_rows], back, along, 1.20))
    faces.extend(strips(high, [r[:3] for r in reversed(back_rows)], back, -along, 1.10))
    # A concave or perforated edge can clip off a small satellite of a larger
    # patch. Absorb just that satellite and remove the now internal seam.
    original = [((name, group), part) for name, group, part in faces]
    merged = merge_fragments(original, minimum)
    absorbed = []
    for role, part in merged:
        for old_role, old_part in original:
            if old_part.area < minimum and role != old_role and part.covers(old_part):
                boundary = part.boundary
                absorbed.append(old_part.boundary.difference(boundary.buffer(1e-7)))
    if absorbed:
        hidden = unary_union(absorbed).buffer(1e-7)
        seams = [segment for line in seams for segment in pieces(line.difference(hidden), "LineString")
                 if segment.length > 1e-6]
    faces = [(name, group, part) for (name, group), part in merged]
    edges = NodedCurves(edge_index, [*seams, *(ring for _,_,p in faces for ring in (p.exterior, *p.interiors))])
    patches = []
    for i, (name, group, part) in enumerate(faces, 1):
        patches.append(dict(id=f"{bed['id']}.F{i}", bed=bed["id"], mix=bed["scene"], flower=True,
                            species=name, cluster=group, shape=part, share=part.area/bed["shape"].area,
                            **palette["plants"][name],
                            knots=[native_knots(r, edges) for r in (part.exterior, *part.interiors)]))
    areas = [patch["shape"] for patch in patches]
    if (abs(sum(p.area for p in areas)-bed["shape"].area) > .001
            or unary_union(areas).symmetric_difference(bed["shape"]).area > .001):
        raise ValueError("花团拼接误差 " + bed["id"])
    return patches, [dict(bed=bed["id"], knots=native_knots(line, edges, closed=False)) for line in seams]


def partition_bed(bed,recipe,mix,number,along,across,minimum,amplitude,inherit=False):
    center,shape = np.asarray(bed["anchor"]),bed["shape"]
    shares = [r["share"] for r in recipe]
    zones,joints = [],[]
    coords = np.asarray(shape.exterior.coords)-center
    u0,u1 = np.min(coords@along)-.1, np.max(coords@along)+.1
    v0,v1 = np.min(coords@across), np.max(coords@across)
    width = v1-v0
    floor = center+np.array([u1,u0])[:,None]*along+(v0-3*width)*across
    wave = width*np.array([-.16,.46,-.38,.10]) * amplitude * (-1 if number%2 else 1)
    base = center + np.linspace(u0,u1,4)[:,None]*along + wave[:,None]*across
    ts = np.linspace(0,1,subdivisions(base,.0015)+1)
    baseline = value(base,ts[:,None])
    previous = Polygon()
    index = dict(bed["edge_index"])
    for j,(row,target) in enumerate(zip(recipe,accumulate(shares)),1):
        if j==len(recipe):
            area = shape.difference(previous)
        else:
            lo,hi = v0-width, v1+width
            for _ in range(23):
                shift = (lo+hi)/2
                points = baseline+shift*across
                mask = Polygon(np.vstack([points,floor]))
                if shape.intersection(mask).area < shape.area*target:
                    lo=shift
                else:
                    hi=shift
            curve = base+shift*across
            for a,b,t0,t1 in zip(map(tuple,points),map(tuple,points[1:]),ts,ts[1:]):
                index[a,b] = curve,t0,t1
                index[b,a] = curve,t1,t0
            for line in pieces(LineString(points).intersection(shape),"LineString"):
                joints.append(dict(bed=bed["id"],knots=cut_knots(line,curve,points,ts)))
            area = shape.intersection(mask.difference(previous))
            previous = mask
        members = list(pieces(area,"Polygon"))
        for k,poly in enumerate(members,1):
            if poly.area < minimum:
                return None
            zones.append(dict(id=f"{bed['id']}.{j}.{k}",bed=bed["id"],mix=mix,tier=j,**row,
                              shape=poly,knots=[native_knots(r,index) for r in (poly.exterior,*poly.interiors)]))
            if inherit:
                zones[-1]["edge_index"]=index
    children = [z["shape"] for z in zones if z["bed"]==bed["id"]]
    if abs(sum(p.area for p in children)-shape.area)>.001 or unary_union(children).symmetric_difference(shape).area>.001:
        raise ValueError("分带拼接误差 "+bed["id"])
    return zones,joints


def island_patches(bed,palette,number,along,back,minimum):
    """Branch a shared curved boundary first in depth, then across the drift; retain each junction."""
    if palette.get("clusters"):
        return flower_drifts(bed, palette, along, back, minimum)
    zones,joints=[],[]
    def branch(parent,node,level):
        if isinstance(node,str):
            row=palette["plants"][node]
            zones.append(dict(id=f"{bed['id']}.F{len(zones)+1}",bed=bed["id"],mix=bed["scene"],flower=True,species=node,
                              shape=parent["shape"],knots=parent["knots"],share=parent["shape"].area/bed["shape"].area,**row))
            return
        shares=node["shares"]
        children=node["children"]
        if len(shares)!=len(children) or min(shares)<=0 or abs(sum(shares)-1)>1e-6:
            raise ValueError("岛式花境分块占比须为正数且合计 1")
        axis,normal=(along,back) if node["axis"]=="depth" else (back,along)
        recipe=[dict(share=v) for v in shares]
        for tilt,wave in [(0,1.6),(0,1.),(15,.8),(-15,.8),(28,.5),(-28,.5),(0,0)]:
            theta=math.radians(tilt)
            result=partition_bed(parent,recipe,"island",number+level,axis*math.cos(theta)+normal*math.sin(theta),
                                 normal*math.cos(theta)-axis*math.sin(theta),minimum,wave*node.get("wave",1.),inherit=True)
            if result is not None and len(result[0])==len(children):
                break
        else:
            raise ValueError(f"{bed['id']} 无法容纳连续花团，请调小花境范围内的分块数或改用分带配方")
        patches,seams=result
        joints.extend(dict(s,bed=bed["id"]) for s in seams)
        for patch,child in zip(patches,children):
            patch["anchor"]=np.asarray(patch["shape"].centroid.coords[0])
            branch(patch,child,level+1)
    branch(bed,palette["layout"],0)
    return zones,joints


def middle_plants(beds, zones, upper, retained, stock, composition, seed, shrubs=None, balls=None, scenes=None,
                  include_shrub_balls=True):
    rng = np.random.default_rng(seed)
    areas = [b["shape"].area for b in beds]
    n = round(sum(areas)*composition["shrubs_per_100m2"]/100) if shrubs is None else shrubs
    if not isinstance(include_shrub_balls, bool):
        raise ValueError("include_shrub_balls 必须为布尔值 true 或 false")
    m = 0 if not include_shrub_balls else (composition["ball_count"] if balls is None else balls)
    if type(m) is not int or m<0:
        raise ValueError("造型球株数须为非负整数")
    pairs = composition["ball_layout"]=="pair"
    if pairs and m%2:
        raise ValueError("对植需要偶数株造型球；单数请选择 shoulder 布局")
    scenes=scenes or {}
    eligible=[not b.get("scene") or scenes[b["scene"]]["ball"] or balls is not None for b in beds]
    grouped=distribute(m//2 if pairs else m,[a if allow else 0 for a,allow in zip(areas,eligible)]) if m and any(eligible) else [0]*len(beds)
    pocket_beds={b["id"] for b,allow in zip(beds,eligible) if b.get("scene") and allow}
    # Place a focal group in each referenced pocket while the user's ball budget lasts.
    for i,b in enumerate(beds):
        donors=[j for j,n in enumerate(grouped) if n>(1 if beds[j]["id"] in pocket_beds else 0)]
        if b["id"] in pocket_beds and grouped[i]==0 and donors:
            j=max(donors,key=lambda j:grouped[j])
            grouped[j]-=1
            grouped[i]+=1
    assigned = distribute(n,areas)
    trunks = np.array([t["xy"] for t in [*upper,*retained]]).reshape(-1,2)
    existing = [(t["xy"],t["diameter_m"]/2) for t in retained]
    result = []
    for i,bed in enumerate(beds):
        poly = bed["shape"]
        layers = [z for z in zones if z["bed"]==bed["id"]]
        max_tier = max(z["tier"] for z in layers)
        back = unary_union([z["shape"] for z in layers if z["tier"]>=max(1,max_tier-1)])
        west,south,east,north = poly.bounds
        sample = rng.uniform((west,south),(east,north),size=(2100,2))
        sample = sample[shapely.contains_xy(back,*sample.T)]
        if not len(sample):
            raise ValueError("中层缺少可种植纵深 "+bed["id"])
        def clear(points, radius, shape):
            ok = shapely.contains_xy(shape,*points.T)
            for trunk in trunks:
                ok &= np.linalg.norm(points-trunk,axis=1)>=radius+.65
            for center,r in existing:
                ok &= np.linalg.norm(points-center,axis=1)>=radius+r+.30
            return ok
        pocket = scenes.get(bed.get("scene"))
        names = (pocket.get("shrubs") or [pocket.get("shrub")]) if pocket else composition["shrubs"]
        ball_name=(pocket.get("ball") if pocket else None) or composition["ball"]
        groups = [(ball_name,pairs,True)]*grouped[i]
        groups.extend((names[(i+j//3)%len(names)],False,False) for j in range(assigned[i]))
        position = (sample-np.asarray(bed["anchor"]))@bed["along"]
        grove = np.asarray(bed["anchor"])+bed["back"]*math.sqrt(poly.area)*.12
        has_drifts = any(z.get("cluster") in {"C1", "C2"} for z in layers)
        for j,(name,pair,is_ball) in enumerate(groups):
            spec = stock[name]
            if spec["form"]!=("ball" if is_ball else "shrub"):
                raise ValueError("中层苗木表的冠形与布置角色不符 "+name)
            rad = spec["crown_m"]/2
            if not math.isfinite(rad) or rad<=0 or not math.isfinite(spec["height_m"]) or spec["height_m"]<=0:
                raise ValueError("中层苗木缺有效高度或冠幅 "+name)
            safe = poly.buffer(-(rad+spec.get("edge_gap_m",.15)))
            offset = bed["along"]*(rad+.5) if pair else np.zeros(2)
            positions = [sample-offset,sample+offset] if pair else [sample]
            ok = np.logical_and.reduce([clear(x,rad,safe)&shapely.contains_xy(back,*x.T) for x in positions])
            if not ok.any():
                raise ValueError(f"{bed['id']} 无法按冠幅布置 {name}；请降低株数或调整组团")
            if is_ball:
                goal = np.quantile(position,.72 if j%2==0 else .28)
                score = np.abs(position-goal)+.22*np.linalg.norm(sample-grove,axis=1)
                if pocket:
                    focus=grove-bed["along"]*.08*math.sqrt(poly.area)
                    score=np.linalg.norm(sample-focus,axis=1)
            else:
                score = np.linalg.norm(sample-grove,axis=1)+rng.uniform(0,1.2,len(sample))
                if pocket and pocket.get("placement")=="rhythm":
                    station=(j-grouped[i]+.5)/assigned[i]
                    score=np.abs(position-np.quantile(position,station))+.15*score
            if pocket and has_drifts:
                if is_ball:
                    station = .68 if j % 2 == 0 else .27
                else:
                    ordinal = j - grouped[i]
                    station = (ordinal + .55) / (assigned[i] + .1)
                station = .14 + .72 * station
                goal = np.quantile(position[ok], station)
                score = np.abs(position-goal) + .14 * score
            k = int(np.argmin(np.where(ok,score,np.inf)))
            for candidate in positions:
                point = candidate[k].tolist()
                zone = next(z for z in layers if z["shape"].covers(Point(point)))
                existing.append((point,rad))
                result.append(dict(id=f"M{len(result)+1:03}",species=name,xy=point,bed=bed["id"],zone=zone["id"],
                                   group=f"{bed['id']}-{j+1}",**spec))
            grove = positions[-1][k] if not is_ball else grove
    return result

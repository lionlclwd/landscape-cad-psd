"""离线绘制地形、分层地被、花境、中层灌木和造型球。坐标及出图单位为米。"""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import copy
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time

import ezdxf
from ezdxf import path as cadpath
import numpy as np
from shapely import get_parts, set_precision
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from concept_grading import Grade, Parcel, contours, place_trees, understory
from ground_patterns import pattern_number
from border_detail import add_detail
from planting_strata import distribute, middle_plants, split_beds

REFS = Path(__file__).resolve().parents[1]/"references"
SCALES = {200:.20,500:.50,1000:1.00}


def read_json(path):
    return json.loads(Path(path).read_text("utf-8-sig"))


def read_library(path):
    library=read_json(path)
    if "scene_book" in library:
        book=read_json(Path(path).parent/library["scene_book"])
        library["middle_stock"].update(book["middle_stock"])
        library["scenes"]={k:dict(v,plants=book["plants"]) for k,v in book["scenes"].items()}
    return library


def save_json(path, data):
    Path(path).write_text(json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")),encoding="utf8")


def file_hash(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def read_boundary(path, layer, units=None, hole_layer=None, retained_layer=None, outlet_layer=None):
    doc = ezdxf.readfile(path)
    unit = units or {6:"m",4:"mm"}.get(doc.units)
    if unit not in ("m","mm"):
        raise ValueError("图纸单位待确认，请指定 --units m 或 mm")
    factor = .001 if unit=="mm" else 1.
    model = list(doc.modelspace())

    def selected(name, default=None):
        values = [e for e in model if e.dxf.layer.casefold()==(name or default).casefold()]
        if name is not None and not values:
            raise ValueError("指定图层为空 "+name)
        return values

    def ring(e):
        if e.dxftype() not in ("LWPOLYLINE","POLYLINE","CIRCLE","ELLIPSE","SPLINE"):
            raise ValueError("场界或排除区须是单个闭合平面对象 "+e.dxf.handle)
        if e.dxftype()=="LWPOLYLINE" and not e.has_arc and tuple(e.dxf.extrusion)==(0.,0.,1.):
            vertices = np.asarray(e.get_points("xy"))*factor
            closed = e.closed or np.linalg.norm(vertices[0]-vertices[-1])<1e-7
        else:
            entity_path = cadpath.make_path(e)
            closed = entity_path.is_closed
            xyz = np.array([tuple(v) for v in entity_path.flattening(.002/factor,segments=8)])*factor
            if np.ptp(xyz[:,2])>.001:
                raise ValueError("场界不在水平面 "+e.dxf.handle)
            vertices = xyz[:,:2]
        if not closed or not np.isfinite(vertices).all():
            raise ValueError("开口或无效边界 "+e.dxf.handle)
        poly = Polygon(vertices)
        if not poly.is_valid or poly.area<=0:
            raise ValueError("场界自交或退化 "+e.dxf.handle)
        return poly

    boundary = selected(layer)
    if len(boundary)!=1:
        raise ValueError("每次选择一个连续场地，场界层应含一个闭合对象")
    outer = ring(boundary[0])
    holes = [ring(e) for e in selected(hole_layer,"EXCLUDE")]
    if any(not outer.covers(h) for h in holes):
        raise ValueError("排除区超出所选场界")
    parcel = Parcel(outer.difference(unary_union(holes)))
    retained = []
    for e in selected(retained_layer,"RETAIN"):
        if e.dxftype()!="CIRCLE" or tuple(e.dxf.extrusion)!=(0.,0.,1.):
            raise ValueError("保留树图层按水平实尺冠圆登记")
        p = [e.dxf.center.x*factor,e.dxf.center.y*factor]
        r = e.dxf.radius*factor
        if parcel.shape.distance(Point(p))<=r:
            retained.append(dict(id=e.dxf.handle,xy=p,diameter_m=2*r))
    outlets = []
    for e in selected(outlet_layer,"OUTLET"):
        if e.dxftype()!="POINT":
            raise ValueError("排水出口图层须使用 POINT")
        p = [e.dxf.location.x*factor,e.dxf.location.y*factor]
        if parcel.shape.exterior.distance(Point(p))>.02:
            raise ValueError("排水出口须在外缘 0.02 m 内")
        outlets.append(p)
    return parcel,retained,outlets,unit


def generate_option(parcel, profile, library, settings, retained=(), outlets=()):
    pf = copy.deepcopy(profile)
    count = settings.get("trees")
    if settings.get("basis_area_m2"):
        factor=math.sqrt(parcel.shape.area/settings["basis_area_m2"])
        if abs(factor-1)>1e-5:
            for row in pf["beds"]:
                row[2]*=factor
                row[3]*=factor
            for hill in pf["hills"]:
                hill[4]*=factor
            if count is None:
                count=round(sum(len(row[7]) for row in pf["beds"])*factor**2)
    if count is not None:
        weights = [len(row[7]) for row in pf["beds"]]
        quotas_by_bed = distribute(count,weights) if count else [0]*len(weights)
        for row,n in zip(pf["beds"],quotas_by_bed):
            names = list(dict.fromkeys(row[7]))
            quotas = distribute(n,[row[7].count(name) for name in names]) if names else []
            row[7] = [name for name,amount in zip(names,quotas) for _ in range(amount)]
    style = settings["style"]
    composition = library["compositions"][settings.get("composition") or library["styles"][style]]
    scenes=dict(library.get("scenes",{}))
    if "island" in library:
        scenes["island"]=library["island"]
    if pf.get("scene_outlines"):
        for i,row in enumerate(pf["beds"],1):
            if f"G{i}" not in pf["scene_outlines"]:
                continue
            mix = settings["mix"]
            if mix == "plan":
                default = "island" if composition["flower_beds"][:1]==[i] else None
                mix = pf.get("ground_by_bed",{}).get(f"G{i}",default)
            row[5] = scenes.get(mix,{}).get("outline",row[5])
    stock = library["trees"]
    for row in pf["beds"]:
        for name in row[7]:
            spec=stock[name]
            if min(spec["height_m"],spec["crown_m"])<=0 or not np.isfinite([spec["height_m"],spec["crown_m"]]).all():
                raise ValueError("苗木表高度或冠幅无效 "+name)
    grade = Grade(parcel,pf)
    beds = understory(parcel,pf)
    drainage = grade.grade_drainage(beds,settings["grid"],outlets)
    curves,metrics = contours(grade,settings["interval"],settings["grid"])
    if settings.get("max_slope") is not None and metrics["max_slope_percent"]>settings["max_slope"]:
        raise ValueError(f"{pf['id']} 实算最大坡度 {metrics['max_slope_percent']:.2f}% 超过指定上限")
    if metrics["interior_grid_depressions"]:
        raise ValueError("设计曲面存在内洼，请调整设计控制")
    trees = place_trees(parcel,grade,beds,stock,pf["seed"],retained,
                        pf.get("edge_gap_m",.45),pf.get("crown_gap_m",.50))
    request = settings.get("ground_pattern") or pf.get("ground_pattern","auto")
    pattern = pattern_number(request,style)
    zones,joints = split_beds(parcel,beds,library["ground_mixes"],composition,settings["mix"],
                              settings.get("view_point"),pf.get("ground_by_bed"),scenes,pattern)
    include_balls = settings.get("include_shrub_balls", True)
    middle = middle_plants(beds,zones,trees,retained,library["middle_stock"],composition,pf["seed"]+1,
                           settings.get("shrubs"),settings.get("balls"),scenes,include_shrub_balls=include_balls)
    for t in trees:
        t["form"] = "small_tree" if t["height_m"]<8 else "canopy"
        t["zone"] = next(z["id"] for z in zones if z["shape"].covers(Point(t["xy"])))
    for t in middle:
        t["z_m"] = float(grade.z(t["xy"]))
    return grade,beds,zones,joints,trees,middle,curves,drainage,metrics


def spline_data(knots, closed):
    nodes = np.asarray(knots).reshape(-1,3,2)
    other = np.roll(nodes,-1,axis=0)
    if not closed:
        nodes,other = nodes[:-1],other[:-1]
    p = np.concatenate((nodes[:,2:3],other[:,:2]),axis=1).reshape(-1,2)
    return np.vstack([nodes[0,1],p]), np.repeat(np.arange(len(nodes)+1),[4]+[3]*(len(nodes)-1)+[4])


def write_drawing(path, parcel, result, pf, retained, settings):
    grade,beds,zones,joints,trees,middle,curves,_,metrics = result
    doc = ezdxf.new("R2013")
    doc.units = ezdxf.units.M
    model = doc.modelspace()
    layers = {"SITE":(7,35),"EXCLUDE":(8,35),"BED-EDGE":(7,25),"BED-JOINT":(8,18),
              "GROUND-AREA":(8,0),"FLOWER-AREA":(8,0),"CONTOUR":(8,13),"CONTOUR-INDEX":(7,25),
              "ELEVATION":(7,18),"DRAINAGE":(7,18),"TREE":(7,25),"SMALL-TREE":(7,20),
              "SHRUB":(7,18),"TOPIARY":(7,18),"RETAIN":(8,25),"SCHEDULE":(7,18),
              "BED-NOTE":(7,18),"BED-LEADER":(8,13),"BED-DIM":(8,13),
              "BED-CLOUD":(8,13),"BED-PATTERN":(8,0)}
    for name,(aci,weight) in layers.items():
        doc.layers.new(name,dxfattribs=dict(color=aci,lineweight=weight))
    for name in ("BED-CLOUD", "BED-PATTERN"):
        doc.layers.get(name).off()
    doc.appids.new("LANDSCAPE")
    doc.styles.new("PLANT",dxfattribs={"font":"simsun.ttc"})
    def tag(entity,*fields):
        entity.set_xdata("LANDSCAPE",[(1000,str(v)) for v in fields])
        return entity
    def label(text,xy,layer="ELEVATION",rotation=0,height=.4):
        return model.add_text(text,dxfattribs=dict(layer=layer,insert=xy,height=height,rotation=rotation,style="PLANT"))
    def spline(knots,closed,z,layer,*metadata):
        points,vector = spline_data(knots,closed)
        e = model.add_spline(degree=3,dxfattribs=dict(layer=layer))
        e.control_points = [(x,y,z) for x,y in points]
        e.knots = vector
        e.closed = closed
        return tag(e,*metadata)
    # Area hatches carry species and heights; the common visible dividing line exists only once.
    for row in zones:
        h = tag(model.add_hatch(dxfattribs=dict(layer="FLOWER-AREA" if row.get("flower") or row["mix"]=="flower" else "GROUND-AREA")),
                row["id"],row["species"],row["height_m"],row["season"],format(row["shape"].area,".6f"))
        h.set_solid_fill(color=252+min(2,row["tier"]-1), style=0)
        # Use measured faces for takeoff. A metric precision grid removes
        # zero-width spikes that can cross after DWG decimal serialization.
        face = set_precision(row["shape"], 1e-8)
        if face.is_empty:
            raise ValueError(f"品种分块 {row['id']} 缺少可量测的填充面")
        for part in get_parts(face):
            for i, ring in enumerate((part.exterior, *part.interiors)):
                h.paths.add_polyline_path(list(ring.coords)[:-1], is_closed=True, flags=1 if i == 0 else 0)
    for r,layer in [(parcel.shape.exterior,"SITE"),*((r,"EXCLUDE") for r in parcel.shape.interiors)]:
        model.add_lwpolyline(list(r.coords)[:-1],close=True,dxfattribs=dict(layer=layer))
    for bed in beds:
        for ring in bed["knots"]:
            spline(ring,True,0.,"BED-EDGE",bed["id"])
    for j in joints:
        spline(j["knots"],j.get("closed",False),0.,"BED-JOINT",j["bed"])
    for c in curves:
        level=c["z_m"]
        major = round(level/settings["interval"])%5==0
        spline(c["knots"],c["closed"],level,"CONTOUR-INDEX" if major else "CONTOUR",level)
        line = LineString(c["xy"])
        if line.length>=12 and (major or round(level/settings["interval"])%3==0):
            p = line.interpolate(.47,normalized=True).coords[0]
            gx,gy = grade.gradient(p)
            label(f"{level:+.2f}",(*p,level),rotation=math.degrees(math.atan2(-gx,gy)))
    for row in [*trees,*middle]:
        layer = {"small_tree":"SMALL-TREE","canopy":"TREE","ball":"TOPIARY","shrub":"SHRUB"}[row["form"]]
        tag(model.add_circle((*row["xy"],row["z_m"]),row["crown_m"]/2,dxfattribs=dict(layer=layer)),
            row["id"],row["species"],row["height_m"],row["crown_m"],row["zone"])
    for row in retained:
        tag(model.add_circle(row["xy"],row["diameter_m"]/2,dxfattribs=dict(layer="RETAIN")),row["id"])
    for xy,z in [(parcel.foot,0.),(metrics["peak"],metrics["max_z_m"])]:
        model.add_point((*xy,z),dxfattribs=dict(layer="ELEVATION"))
        label(f"{z:+.2f}",(xy[0]+.45,xy[1]+.2,z))
    for station in (.25,.5,.75):
        p = parcel.at(station,.5)
        g = grade.gradient(p)
        size = np.linalg.norm(g)
        if size<1e-6:
            continue
        p2 = p-g/size*1.8
        if not parcel.shape.covers(LineString([p,p2])) or grade.z(p2)>=grade.z(p):
            continue
        model.add_line(p,p2,dxfattribs=dict(layer="DRAINAGE"))
        wing = np.array([-g[1],g[0]])/size*.22
        q = p2+g/size*.45
        model.add_lwpolyline([q+wing,p2,q-wing],dxfattribs=dict(layer="DRAINAGE"))
        label(f"{size*100:.1f}%",p+.3,layer="DRAINAGE")
    x0,y0,x1,y1 = parcel.shape.bounds
    note = [pf["title"],f"1:{settings['scale']}   等高距 {settings['interval']:.2f} m",
            "设计相对标高 / 坡脚 0.00 m", "乔灌木 / 株"]
    note.extend(f"{n}   {v}" for n,v in Counter(t["species"] for t in trees+middle).items())
    note.append("地被及花境 / 平方米")
    areas = Counter()
    for z in zones:
        areas[z["species"]] += z["shape"].area
    note.extend(f"{n}   {v:.1f}" for n,v in areas.items())
    for i,text in enumerate(note):
        label(text,(x1+3,y1-i*1.6),"SCHEDULE",height=.75)
    for bed in beds:
        if bed.get("scene"):
            add_detail(doc, bed, [z for z in zones if z["bed"]==bed["id"]],
                       [j for j in joints if j["bed"]==bed["id"]],
                       [t for t in middle if t["bed"]==bed["id"]], spline_data)
    doc.set_modelspace_vport(height=max(y1-y0,(x1-x0+30)*.7)*1.18,center=((x0+x1+10)/2,(y0+y1)/2))
    doc.saveas(path)
    saved = ezdxf.readfile(path)
    audit = saved.audit()
    if audit.errors or audit.fixes:
        raise ValueError(f"DXF 回读异常 {len(audit.errors)} 错误 / {len(audit.fixes)} 修复")
    return dict(Counter(e.dxftype() for e in saved.modelspace()))


def area_record(row):
    s = row["shape"]
    fields = {k:v for k,v in row.items() if k not in {"shape","along","across","back","edge_index","trees"}}
    return dict(**fields,area_m2=s.area,rings=[list(r.coords) for r in (s.exterior,*s.interiors)])


def worker(task):
    from shapely import from_wkb
    wkb,pf,library,settings,retained,outlets,folder,source_hash = task
    start = time.perf_counter()
    parcel = Parcel(from_wkb(wkb))
    result = generate_option(parcel,pf,library,settings,retained,outlets)
    grade,beds,zones,joints,trees,middle,curves,drainage,metrics = result
    name = pf["id"]
    dxf = folder/(name+".dxf")
    counts = write_drawing(dxf,parcel,result,pf,retained,settings)
    report = dict(id=name,title=pf["title"],kind="design",unit="m",project_sha256=source_hash,
                  datum="场界长轴起点坡脚为相对零点",foot=parcel.foot.tolist(),bounds=list(parcel.shape.bounds),
                  area_m2=parcel.shape.area,interval_m=settings["interval"],style=settings["style"],
                  metrics=metrics,drainage=drainage,contours=curves,beds=[area_record(b) for b in beds],
                  zones=[area_record(z) for z in zones],joints=joints,trees=trees,middle=middle,retained=retained)
    data = folder/(name+".json")
    save_json(data,report)
    with (folder/(name+".csv")).open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.writer(stream)
        writer.writerow(["编号","类型","品种","设计高 m","设计冠幅 m","实算面积 m²","X m","Y m","相对高程 m","所属组团","地被分块","观赏期","规格依据"])
        for t in trees+middle:
            writer.writerow([t["id"],t["form"],t["species"],t["height_m"],t["crown_m"],"",*t["xy"],t["z_m"],t["bed"],t["zone"],
                             t.get("season",""),t.get("source",library["specification"])])
        for z in zones:
            writer.writerow([z["id"],z["mix"],z["species"],z["height_m"],"",round(z["shape"].area,3),"","","",z["bed"],z["id"],z["season"],library["specification"]])
    return dict(id=name,title=pf["title"],entities=counts,trees=len(trees),middle=len(middle),zones=len(zones),
                design_sha256=file_hash(data),dxf_sha256=file_hash(dxf),elapsed_s=time.perf_counter()-start)


def parser():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("boundary",type=Path,help="含 SITE 闭合场界的 DXF")
    ap.add_argument("output",type=Path,help="本批成品目录")
    ap.add_argument("--boundary-layer",default="SITE")
    for arg in ("hole-layer","retained-layer","outlet-layer"):
        ap.add_argument("--"+arg)
    ap.add_argument("--units",choices=["m","mm"])
    ap.add_argument("--project-source",type=Path,help="同项目原始文件，仅计算配套彩平的工程指纹")
    ap.add_argument("--options",type=Path,default=REFS/"zw-grading-options.json")
    ap.add_argument("--library",type=Path,default=REFS/"planting-strata.json")
    ap.add_argument("--variants",nargs="+",help="如 ridge saddle lawn")
    ap.add_argument("--style")
    ap.add_argument("--composition",help="natural / garden / formal / open 或自定义")
    ap.add_argument("--mix",default="plan",help="plan / single / woodland / flower / island 或自定义")
    ap.add_argument("--ground-pattern", choices=["auto",*map(str,range(1,10))], help="地被形式，默认随风格")
    for arg in ("trees","shrubs","balls"):
        ap.add_argument("--"+arg,type=int)
    ap.add_argument("--scale",type=int,choices=SCALES)
    ap.add_argument("--grid",type=float,default=.4)
    ap.add_argument("--max-slope",type=float,help="项目指定的最大坡度（百分比）")
    ap.add_argument("--workers",type=int,default=min(4,os.cpu_count() or 1))
    return ap


def run(args):
    clock=time.perf_counter()
    cfg,library = read_json(args.options),read_library(args.library)
    options = cfg["options"]
    names = [p["id"] for p in options]
    if len(set(n.casefold() for n in names))!=len(names) or any(not re.fullmatch(r"[a-z][a-z0-9_-]{0,50}",n) or
            n in {"con","prn","aux","nul",*(f"{a}{j}" for a in ("lpt","com") for j in range(1,10)),"run"} for n in names):
        raise ValueError("方案编号须为唯一、安全的小写英文文件名")
    if args.variants:
        if len(set(args.variants))!=len(args.variants) or not set(args.variants)<=set(names):
            raise ValueError("方案重复或未知，可选 "+" ".join(names))
        options=[options[names.index(n)] for n in args.variants]
    if not options or args.workers<1 or any(v is not None and v<0 for v in (args.trees,args.shrubs,args.balls)):
        raise ValueError("检查方案数量、并发数或株数")
    if args.max_slope is not None and (not math.isfinite(args.max_slope) or args.max_slope<=0):
        raise ValueError("最大坡度须为有限正百分数")
    parcel,retained,outlets,unit = read_boundary(args.boundary,args.boundary_layer,args.units,args.hole_layer,args.retained_layer,args.outlet_layer)
    scale = args.scale or cfg["scale"]
    settings = dict(style=args.style or cfg["style"],composition=args.composition,mix=args.mix,scale=scale,
                    interval=SCALES[scale],grid=args.grid,max_slope=args.max_slope,trees=args.trees,
                    shrubs=args.shrubs,balls=args.balls,view_point=cfg.get("view_point"),basis_area_m2=cfg.get("basis_area_m2"),
                    ground_pattern=args.ground_pattern or cfg.get("ground_pattern"))
    dest = args.output.resolve()
    if dest.exists():
        raise FileExistsError(f"成品目录已存在，请选择新目录：{dest}")
    dest.parent.mkdir(parents=True,exist_ok=True)
    source_hash=file_hash(args.boundary)
    project_hash=file_hash(args.project_source) if args.project_source else source_hash
    workers=min(args.workers,len(options),os.cpu_count() or 1,61 if os.name=="nt" else args.workers)
    with tempfile.TemporaryDirectory(prefix=".grading-",dir=dest.parent) as tmp:
        folder=Path(tmp)/"drawings"
        folder.mkdir()
        tasks=[(parcel.shape.wkb,p,library,settings,retained,outlets,folder,project_hash) for p in options]
        if workers==1:
            rows=list(map(worker,tasks))
        else:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                rows=list(pool.map(worker,tasks))
        manifest=dict(source_sha256=source_hash,project_sha256=project_hash,source_unit=unit,workers=workers,settings=settings,options=rows,
                      area_m2=parcel.shape.area,elapsed_s=time.perf_counter()-clock)
        save_json(folder/"run.json",manifest)
        folder.rename(dest)
    return manifest


if __name__=="__main__":
    try:
        print(json.dumps(run(parser().parse_args()),ensure_ascii=False))
    except (OSError,ValueError,KeyError,ezdxf.DXFError) as exc:
        sys.exit(f"离线绘图失败：{exc}")

"""Register a reviewed ZW planting construction drawing with its paper schedule and native ground curves."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re
import struct

import ezdxf
from ezdxf import bbox
from ezdxf.path import Command, from_hatch, make_path
import numpy as np
from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union
from ground_relations import construction_faces, tree_ground

ROOT=Path(__file__).resolve().parents[1]
DEFAULT=ROOT/"references/zw-construction.json"


def read(p):
    return json.loads(Path(p).read_text("utf8"))


def save(p,data):
    Path(p).write_text(json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")),"utf8")


def fingerprint(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def paper_stock(paper,doc,cfg):
    texts=list(paper.query("TEXT"))
    for field,header in cfg["table_headers"].items():
        lo,hi=cfg["table_x"][field]
        if not any(e.plain_text()==header and lo<e.dxf.insert.x<hi for e in texts):
            raise ValueError("Changed stock table header "+header)
    lots=[]
    for h in cfg["schedule_rows"]:
        anchor=doc.entitydb[h]
        values={}
        handles={}
        for field,(lo,hi) in cfg["table_x"].items():
            cells=[e for e in texts if lo<e.dxf.insert.x<hi and abs(e.dxf.insert.y-anchor.dxf.insert.y)<3.4]
            if not cells and field=="branch_cm":
                continue
            if len(cells)!=1:
                raise ValueError(f"Ambiguous schedule cell {h}/{field}")
            cell=cells[0]
            values[field]=cell.dxf.text if not cell.dxf.text.isdigit() else int(cell.dxf.text)
            handles[field]=cell.dxf.handle
        lots.append(dict(row=int(anchor.dxf.text),row_handle=h,cells=handles,**values))
    return lots


def payload(entity):
    tags=entity.acdb_proxy_entity
    start=next((i for i,t in enumerate(tags) if t.code==161),None)
    return b"".join(t.value for t in tags[start+1:] if t.code==310) if start is not None else b""


def shifted(data,bits):
    if not data or not bits:
        return data
    value=int.from_bytes(data,"big")<<bits
    return (value&((1<<(8*len(data)))-1)).to_bytes(len(data),"big")


def label_at(data,offset):
    if offset<1 or offset>=len(data):
        return None
    length=data[offset-1]
    if length<2 or offset+length>len(data) or data[offset+length-1]!=0:
        return None
    try:
        text=data[offset:offset+length-1].decode("gbk")
    except UnicodeError:
        return None
    return text if text.isprintable() else None


def annotation(e):
    """Read the verified GBK length-prefixed fields of these ZW proxy classes."""
    data=payload(e)
    aligned=shifted(data,6)
    # Field lengths preceding the string can vary with the serialized leader options.
    found=[]
    for pos in range(30,min(160,len(aligned))):
        text=label_at(aligned,pos)
        descriptive=bool(text and pos==66 and re.match(r"^(保留原有|中间隔离带栽植)",text))
        if text and re.match(r"^[\u4e00-\u9fff]",text) and (descriptive or re.search(r"[(（].*\d",text)):
            found.append(text)
    notes=[]
    for pos in range(1,len(data)):
        text=label_at(data,pos)
        if text and re.search(r"间距|具体栽植|^X=[\d.]+;Y=",text):
            notes.append(text)
    return dict(handle=e.dxf.handle,layer=e.dxf.layer,labels=list(dict.fromkeys(found)),notes=notes)


def associate_ground(rows,notes,doc,domain,factor):
    faces=[r for r in rows if r["fill"]]
    shapes=[]
    for r in faces:
        shape=Polygon(r["rings"][0]["points"])
        for ring in r["rings"][1:]:
            shape=shape.symmetric_difference(Polygon(ring["points"]))
        shapes.append(shape)
    tree=STRtree(shapes)
    west,south,east,north=domain.bounds
    proposals=defaultdict(list)
    for note in notes:
        if note["layer"]!="灌木名" or len(note["labels"])!=1:
            continue
        text=note["labels"][0]
        match=re.fullmatch(r"(.+?)\s*[(（]\s*(\d+(?:\.\d+)?)\s*[)）]\s*",text)
        if not match:
            continue
        stated=float(match[2])
        data=payload(doc.entitydb[note["handle"]])
        candidates={}
        for i in range(len(data)-15):
            x,y=struct.unpack_from("<dd",data,i)
            x,y=x*factor,y*factor
            if not west<x<east or not south<y<north:
                continue
            for j in tree.query(Point(x,y),predicate="within"):
                if abs(shapes[j].area-stated)<=.55:
                    candidates[int(j)]=[x,y]
        if len(candidates)==1:
            j,xy=candidates.popitem()
            proposals[j].append(dict(label=match[1].strip(),note=note["handle"],xy=xy,stated_m2=stated))
    for j,items in proposals.items():
        if len(items)==1:
            faces[j]["annotation"]=items[0]


def curve_record(path,closed,factor):
    """Convert exact lines and Bézier control points to metre coordinates, keeping the original winding."""
    xy=lambda p:[float(p.x)*factor,float(p.y)*factor]
    first=xy(path.start)
    knots=[[*first,*first,*first]]
    for op in path:
        end=xy(op.end)
        if op.type==Command.CURVE4_TO:
            a,b=xy(op.ctrl1),xy(op.ctrl2)
        elif op.type==Command.CURVE3_TO:
            a=(np.array(knots[-1][2:4])/3+2*np.array(xy(op.ctrl))/3).tolist()
            b=(np.array(end)/3+2*np.array(xy(op.ctrl))/3).tolist()
        elif op.type==Command.LINE_TO:
            a,b=knots[-1][2:4],end
        else:
            raise ValueError("Discontinuous native path must be split before conversion")
        knots[-1][4:6]=a
        knots.append([*b,*end,*end])
    if closed and math.dist(knots[-1][2:4],first)<.00002:
        knots[0][:2]=knots.pop()[:2]
    poly=[xy(p) for p in path.flattening(.015/factor,segments=4)]
    if closed and poly[0]!=poly[-1]:
        poly.append(poly[0])
    return dict(knots=knots,points=poly)


def grounds(model,cfg):
    entities=[e for e in model if e.dxf.layer==cfg["ground_layer"]]
    rows=[]
    used=set()
    issues=[]
    factor=cfg["model_to_m"]
    for e in sorted(entities,key=lambda e:e.dxftype()!="HATCH"):
        h=e.dxf.handle
        if h in used:
            continue
        if e.dxftype()=="HATCH":
            paths=list(from_hatch(e))
            if len(paths)!=len(e.paths):
                raise ValueError("Disconnected hatch paths "+h)
            links=[v for ring in e.paths for v in ring.source_boundary_objects]
            used.update(links)
            closed=True
        elif e.dxftype() in ("LWPOLYLINE","SPLINE"):
            paths=[make_path(e)]
            closed=e.closed or paths[0].start.distance(paths[0].end)*factor<=.00001
            links=[]
        else:
            continue
        curves=[curve_record(p,closed,factor) for p in paths if len(p)]
        if not curves:
            continue
        polygons=[Polygon(r["points"]) for r in curves] if closed else []
        if any(not shape.is_valid or shape.area<.001 for shape in polygons):
            issues.append(h)
            closed=False
        geom=LineString(curves[0]["points"])
        if closed:
            geom=polygons[0]
            for inner in polygons[1:]:
                geom=geom.symmetric_difference(inner)
        row=dict(handle=h,kind=e.dxftype(),fill=bool(closed),rings=curves,bounds=list(geom.bounds),
                 area_m2=geom.area if closed else None,linked_boundaries=links)
        rows.append(row)
    return rows,issues


def extract(dxf,cfg,dwg):
    if fingerprint(dwg)!=cfg["dwg_sha256"]:
        raise ValueError("The source drawing differs from the registered sheet")
    doc=ezdxf.readfile(dxf)
    m=doc.modelspace()
    paper=doc.layouts.get(cfg["paper"])
    f=cfg["model_to_m"]
    lots=paper_stock(paper,doc,cfg)
    grades={cfg["table_aliases"].get(v["name"],v["name"])+str(v["trunk_cm"]):v for v in lots}
    zones={h:[(x*f,y*f) for x,y in doc.entitydb[h].get_points("xy")] for h in cfg["sections"]}
    domain=unary_union([Polygon(p) for p in zones.values()])
    block_sizes={}
    plants=[]
    excluded=[]
    conflicts=Counter()
    for e in m.query("INSERT"):
        lay,name=e.dxf.layer,e.dxf.name
        if lay in ("0","网格","网格2"):
            continue
        pos=e.ocs().to_wcs(e.dxf.insert)
        xy=[pos.x*f,pos.y*f]
        if not domain.covers(Point(xy)):
            excluded.append(dict(handle=e.dxf.handle,layer=lay,xy=xy))
            continue
        kind="retained" if lay==cfg["retained_layer"] else "accent_shrub" if lay==cfg["accent_shrub_layer"] else "tree"
        if name not in block_sizes:
            extent=bbox.extents(doc.blocks[name])
            if not extent.has_data:
                raise ValueError("No symbol bounds "+name)
            block_sizes[name]=[extent.size.x,extent.size.y]
        sx,sy=block_sizes[name]
        symbol=max(abs(e.dxf.xscale)*sx,abs(e.dxf.yscale)*sy)*f
        lot=grades.get(lay)
        spec=re.search(r"(?:%%c|[Ø∅φ]|D)(\d+)",name,re.I)
        mismatch=bool(spec and re.search(r"\d+$",lay) and str(int(spec[1]))!=re.search(r"\d+$",lay)[0])
        if mismatch:
            conflicts[lay+" / "+name]+=1
            lot=None
        plants.append(dict(handle=e.dxf.handle,layer=lay,block=name,kind=kind,xy=xy,symbol_m=symbol,
                           diameter_m=lot["crown_cm"]*.01 if lot else symbol,stock_row=lot["row"] if lot else None,
                           species=re.sub(r"(?:丛生|[\d-]+)$","",lay) if kind=="tree" else lay,
                           grade_conflict=mismatch))
    rows,invalid=grounds(m,cfg)
    notes=[annotation(e) for e in m.query("ACAD_PROXY_ENTITY") if e.dxf.layer in ("灌木名","乔木名","网格")]
    associate_ground(rows,notes,doc,domain,f)
    sheets=[]
    for e in paper.query('ACAD_PROXY_ENTITY[layer=="DIM_SYMB"]'):
        data=payload(e)
        name=next((s for i in range(1,min(45,len(data))) if (s:=label_at(data,i)) and
                   re.match(r"(分区[一二三四]|植物总平|大乔点位)",s)),None)
        if not name:
            raise ValueError("Unrecognized drawing caption "+e.dxf.handle)
        sheets.append(dict(handle=e.dxf.handle,name=name))
    vps=[dict(handle=v.dxf.handle,scale=round(v.dxf.view_height/v.dxf.height),frozen=len(v.frozen_layers))
         for v in paper.query("VIEWPORT") if v.dxf.id>1]
    refs=[dict(block=b.name,stored_file=Path(b.block.dxf.xref_path).name,embedded_entities=len(b))
          for b in doc.blocks if b.block.is_xref or b.block.is_xref_overlay]
    lws=m.query('LWPOLYLINE[layer=="'+cfg["ground_layer"]+'"]')
    stats=dict(model_entities=len(m),plant_counts=Counter(p["kind"] for p in plants),stocks=sum(l["count"] for l in lots),
               stock_symbols=Counter(p["stock_row"] for p in plants if p["stock_row"]),outside=excluded,
               conflicts=conflicts,ground_entities=Counter(e.dxftype() for e in m if e.dxf.layer==cfg["ground_layer"]),
               open_flag_coincident=sum(not e.closed and math.dist(e.get_points("xy")[0],e.get_points("xy")[-1])*f<.00001 for e in lws),
               polyline_with_arcs=sum(e.has_arc for e in lws),invalid_fill=invalid,
               matched_ground_notes=sum("annotation" in r for r in rows),views=Counter(v["scale"] for v in vps))
    relations=tree_ground(construction_faces(rows),((p["handle"],p["xy"],p["diameter_m"]/2) for p in plants))
    actual=Counter(p["stock_row"] for p in plants if p["stock_row"])
    if actual!={l["row"]:l["count"] for l in lots}:
        raise ValueError("Stock quantities and registered model instances differ")
    return dict(dwg_sha256=cfg["dwg_sha256"],dxf_sha256=fingerprint(dxf),unit="m",sections=zones,lots=lots,tree_ground=relations,
                plants=plants,ground=rows,annotations=notes,sheets=sheets,views=vps,xrefs=refs,stats=stats)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dxf",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--mapping",type=Path,default=DEFAULT)
    parser.add_argument("--dwg",type=Path)
    args=parser.parse_args()
    cfg=read(args.mapping)
    result=extract(args.dxf,cfg,args.dwg or ROOT.parent/cfg["drawing"])
    save(args.output,result)
    print(json.dumps(result["stats"],ensure_ascii=False))

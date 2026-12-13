"""Read the delivered Photoshop and CAD files and compare them with source planting and survey entities."""
import argparse
from collections import Counter
from functools import lru_cache
import math
from pathlib import Path

import ezdxf
from ezdxf import bbox
from ezdxf.path import from_hatch, make_path
import numpy as np
from PIL import Image, ImageChops
from psd_tools import PSDImage
from psd_tools.psd.vector import Path as NativePath
from shapely.geometry import Point, Polygon, LineString, box
from shapely.ops import unary_union

from construction_board import CaseArt, ground_color
from construction_planting import DEFAULT, ROOT, curve_record, fingerprint, read, save
from ground_relations import construction_faces
from planting_design import ring_shape
from turtleback import flatten_knots
from verify_print_board import check_layer_pixels, hole_count, require


def persisted(work, dest):
    job = read(work/"job.json")
    name = Path(job["output"]).name
    source = dest/name
    psd = PSDImage.open(source)
    with Image.open(dest/Path(job["preview"]).name) as png, Image.open(job["before"]) as before:
        rgb = png.convert("RGB")
        require(ImageChops.difference(rgb,before.convert("RGB")).getbbox() is None,"Pre-save/reopen pixels differ")
        require(ImageChops.difference(rgb,psd.topil(apply_icc=False).convert("RGB")).getbbox() is None,"PSD composite differs")
    require(list(psd.size)==job["size"],"Saved print dimensions differ")
    groups = {g.name:g for g in psd}
    text = list(groups[job["type_group"]])
    require(Counter(t.text for t in text)==Counter(t["text"] for t in job["texts"]),"Saved labels differ")
    page = box(0,0,*psd.size)
    for i,t in enumerate(text):
        bounds = box(*t.bbox)
        require(page.covers(bounds) and all(bounds.intersection(box(*q.bbox)).area==0 for q in text[i+1:]),"Text collision "+t.name)
    paths = {}
    for key,item in psd.image_resources.items():
        if 2000<=key<=2997:
            paths[item.name] = [[(k.anchor[1]*psd.width,k.anchor[0]*psd.height) for k in sub]
                                for sub in NativePath.frombytes(item.data) if hasattr(sub,"__len__") and len(sub)>=2]
    receipt=read(work/"native.json")
    require(receipt["status"]=="success","Photoshop receipt differs")
    info=dict(sha256=fingerprint(source),png_before_reopen_and_composite_equal=True,nonoverlapping_texts=len(text),
              photoshop_version=receipt["version"],native_elapsed_seconds=receipt["elapsed_seconds"])
    return psd,groups,paths,info


def check_points(actual, expected, label, tolerance=.01):
    require(len(actual)==len(expected) and len(expected)>0,"Point count differs "+label)
    delta=max(math.dist(a,b) for a,b in zip(actual,expected))
    require(delta<=tolerance,f"{label} differs by {delta:.6f}")
    return delta


def knots(layer, size, expected, project):
    require(layer.kind=="shape" and layer.is_visible(),layer.name)
    masks=layer.vector_mask.paths
    require(len(masks)==len(expected),"Ring count "+layer.name)
    errors=[]
    for native,ring in zip(masks,expected):
        require(native.is_closed() and native.operation==0,"Winding operation "+layer.name)
        actual=[(p[1]*size[0],p[0]*size[1]) for k in native for p in (k.preceding,k.anchor,k.leaving)]
        ref=[project(v[t:t+2]) for v in ring for t in (0,2,4)]
        errors.append(check_points(actual,ref,layer.name))
    return max(errors)


def check_fill(layer, expected):
    channels=layer.tagged_blocks.get_data(b"SoCo")[b"Clr "]
    actual=bytes(round(float(channels[c])) for c in (b"Rd  ",b"Grn ",b"Bl  ")).hex().upper()
    require(actual==expected.upper(),"Source fill color "+layer.name)


def cad_read(path):
    doc=ezdxf.readfile(path)
    audit=doc.audit()
    require(not audit.errors and not audit.fixes,"DXF audit "+path.name)
    return doc


def planting(scene, srcfile, work, dest):
    cfg=read(DEFAULT)
    require(fingerprint(srcfile)==scene["dxf_sha256"] and
            fingerprint(ROOT.parent/cfg["drawing"])==scene["dwg_sha256"],"CAD fingerprints differ")
    src=ezdxf.readfile(srcfile)
    psd,groups,paths,info=persisted(work,dest)
    reg=read(work/"register.json")
    factor=cfg["model_to_m"]
    pp=reg["ppm"]
    west,_,_,north=reg["window"]
    left,top,right,bottom=reg["frame"]
    project=lambda p:(left+(p[0]-west)*pp,top+(north-p[1])*pp)
    lots={}
    for row in scene["lots"]:
        cells=row["cells"]
        name=src.entitydb[cells["name"]].plain_text()
        grade=src.entitydb[cells["trunk_cm"]].plain_text()
        lots[cfg["table_aliases"].get(name,name)+grade]=(
            int(src.entitydb[row["row_handle"]].plain_text()),float(src.entitydb[cells["crown_cm"]].plain_text())/100,
            int(src.entitydb[cells["count"]].plain_text()))

    @lru_cache
    def symbol_size(block):
        bounds=bbox.extents(src.blocks[block]).size
        return bounds.x,bounds.y

    art=CaseArt(cfg["style"],cfg["detail_scale"])
    reviewed=cad_read(dest/"ZW-四分区种植核对.dxf")
    require(reviewed.units==4,"Planting DXF units")
    blocks={e.get_xdata("ZW_SOURCE")[0].value:e for e in reviewed.modelspace().query("INSERT")}
    require(set(blocks)=={p["handle"] for p in scene["plants"]},"All-zone CAD planting IDs")
    positions={}
    all_lots=Counter()
    crop={}
    for t in scene["plants"]:
        h=t["handle"]
        e=src.entitydb[h]
        p=e.ocs().to_wcs(e.dxf.insert)
        where=[p.x*factor,p.y*factor]
        lot=lots.get(e.dxf.layer)
        if lot:
            row,diameter,count=lot
            all_lots[row]+=1
            require(t["stock_row"]==row,"Paper row "+h)
        else:
            sx,sy=symbol_size(e.dxf.name)
            diameter=factor*max(abs(e.dxf.xscale)*sx,abs(e.dxf.yscale)*sy)
        verify=blocks[h]
        require(math.dist((p.x,p.y),(verify.dxf.insert.x,verify.dxf.insert.y))<.0001 and
                max(abs(factor*k-diameter) for k in (verify.dxf.xscale,verify.dxf.yscale))<1e-7,"CAD plant "+h)
        x,y=project(where)
        if left<=x<right and top<=y<bottom:
            crop[h]=t
            positions[h]=(x,y,diameter*pp/2)
    require(all_lots=={row:n for row,d,n in lots.values()},"11 paper rows versus model")
    source_trees={v.name.split()[0]:v for g in ("点缀灌木","乔木单株","保留植物") if g in groups for v in groups[g]}
    require(set(crop)==set(source_trees)=={r["handle"] for r in reg["plants"]},"Visible plant set differs")
    saved_centers=paths["Plant_centers"]
    require(len(saved_centers)==len(crop),"Plant locator count")
    errors=[]
    for row,locator in zip(reg["plants"],saved_centers):
        h=row["handle"]
        x,y,radius=positions[h]
        errors.append(check_points(locator,[(x-radius,y),(x,y),(x+radius,y)],h))
        layer=source_trees[h]
        motif=art.motif(crop[h])
        side=max(1,round(radius*2))
        image,alpha=art.glyph(motif,side,int(h,16)%4)
        require(layer.opacity==alpha and layer.is_visible() and motif==row["asset"],"Crown opacity or CASE "+h)
        check_layer_pixels(layer,image,round(x-side/2),round(y-side/2))
    shape_group=groups["施工种植面 · 原图弧线"]
    valid={g["handle"]:g for g in scene["ground"] if g["fill"] and box(*g["bounds"]).intersects(box(*reg["window"]))}
    require(set(valid)=={l.name.split()[0] for l in shape_group},"Ground set in crop")
    max_curve=0
    holes=0
    all_faces=construction_faces(scene["ground"])
    total_holes=sum(hole_count(geom) for geom in all_faces.values())
    for layer in shape_group:
        h=layer.name.split()[0]
        e=src.entitydb[h]
        native=list(from_hatch(e)) if e.dxftype()=="HATCH" else [make_path(e)]
        rings=[curve_record(p,True,factor)["knots"] for p in native]
        source_holes=hole_count(all_faces[h])
        holes+=source_holes
        if len(rings)>1:
            sampled=[]
            for native_ring in layer.vector_mask.paths:
                controls=[[v for p in (k.preceding,k.anchor,k.leaving) for v in (p[1]*psd.width,p[0]*psd.height)] for k in native_ring]
                sampled.append(flatten_knots(controls,.01))
            require(hole_count(ring_shape(sampled))==source_holes,"Interior-hole topology "+h)
        max_curve=max(max_curve,knots(layer,psd.size,rings,project))
        check_fill(layer,ground_color(valid[h],art.colors))
    require("地被内等高线" not in groups or any(n.startswith("BedContour_") for n in paths),"Missing terrain paths")
    return dict(info,original_dwg_sha256=scene["dwg_sha256"],whole_project_cad_plants=len(blocks),
                stock_rows=len(lots),stock_plants=sum(all_lots.values()),local_original_crowns=len(crop),
                max_center_or_radius_endpoint_px=max(errors),native_ground_faces=len(shape_group),
                all_ground_holes=total_holes,local_ground_holes=holes,max_bezier_control_error_px=max_curve,center_relations=scene["tree_ground"]["counts"],
                native_ground_contours=sum(n.startswith("BedContour_") for n in paths))


def terrain(work, dest, survey_file):
    data=read(work/"terrain.json")
    require(fingerprint(survey_file)==data["dxf_sha256"],"Survey source identity")
    src=ezdxf.readfile(survey_file)
    actual=cad_read(dest/"新城-实测地形核对.dxf")
    require(actual.units==6,"Survey DXF units")
    model=actual.modelspace()
    pts=data["points"]
    xyz={h:[src.entitydb[h].dxf.insert.x,src.entitydb[h].dxf.insert.y,float(src.entitydb[t].plain_text())]
         for h,t in data["text_handles"].items()}
    require(xyz==pts and set(map(tuple,xyz.values()))=={tuple(e.dxf.location) for e in model.query("POINT")},"Survey marks")
    faces=[]
    native_faces=[{tuple(e.dxf.get("vtx"+str(i))) for i in range(3)} for e in model.query("3DFACE")]
    for f in data["triangles"]:
        arr=np.array([xyz[h] for h in f["nodes"]])
        require(set(map(tuple,arr)) in native_faces,"Missing survey triangle")
        normal=np.cross(arr[1]-arr[0],arr[2]-arr[0])
        grad=-normal[:2]/normal[2]
        require(abs(np.linalg.norm(grad)*100-f["slope_percent"])<1e-7 and
                (f["downhill"] is None or np.dot(grad,f["downhill"])<0),"Downhill direction or slope")
        faces.append((Polygon(arr[:,:2]),arr[0],grad))
    require(len(native_faces)==len(faces),"Extra DXF triangle")
    psd,groups,paths,info=persisted(work,dest)
    ppm=200/25.4*1000/200
    west,_,_,north=data["bounds"]
    xy=lambda p:(155+(p[0]-west)*ppm,330+(north-p[1])*ppm)
    right=lambda p:(xy(p)[0]+655,xy(p)[1])
    plan=data["planting"]
    cover=unary_union([ring_shape(r["loops"]) for r in plan["ground"]])
    require(list(groups).index("方案地被")<list(groups).index("地被内等高线")<list(groups).index("地被上方案树"),"Understory order")
    art=CaseArt(plan["settings"]["style"],200)
    ground_layers={l.name:l for l in groups["方案地被"]}
    for r in plan["ground"]:
        layer=ground_layers[r["name"]]
        check_fill(layer,r["color"])
        controls=r.get("bezier_loops") or [[list(p)*3 for p in ring] for ring in r["loops"]]
        knots(layer,psd.size,controls,right)
    require(len(paths["Study_centers"])==len(plan["trees"])==len(model.query("CIRCLE")),"Proposal trees")
    for t,loc,circle in zip(plan["trees"],paths["Study_centers"],model.query("CIRCLE")):
        require(cover.contains(Point(t["center"])) and math.dist(t["center"],tuple(circle.dxf.center)[:2])<1e-7 and
                abs(t["r"]-circle.dxf.radius)<1e-7,"Tree in wrong bed or wrong metric crown")
        x,y=right(t["center"])
        radius=t["r"]*ppm
        check_points(loc,[(x-radius,y),(x,y),(x+radius,y)],t["handle"])
        side=round(radius*2)
        layer=next(l for l in groups["地被上方案树"] if l.name.split()[0]==t["handle"])
        image,alpha=art.glyph(t["style_asset_id"],side,t["motif_index"]%4)
        require(layer.opacity==alpha,"Proposal crown opacity")
        check_layer_pixels(layer,image,round(x-side/2),round(y-side/2))
    raw=[LineString(c["xy"]) for c in data["contours"]]
    upper={}
    z_error=0
    for key,prefix,project,layer_name in (("contours","Contour",xy,"EXISTING_CONTOURS"),
                                         ("bed_contours","BedContour",right,"BED_CONTOURS")):
        cad=list(model.query(f'LWPOLYLINE[layer=="{layer_name}"]'))
        require(len(cad)==len(data[key]),layer_name)
        for i,(c,e) in enumerate(zip(data[key],cad),1):
            z=c["z_m"]
            require(abs(e.dxf.elevation-z)<1e-7,"CAD contour elevation")
            points=e.get_points("xy")
            check_points(points,c["xy"],layer_name,1e-7)
            check_points(paths[f"{prefix}_{i}_{z:.2f}"][0],[project(p) for p in points],layer_name)
            if key=="bed_contours":
                upper.setdefault(c["source"]-1,[]).append(LineString(points))
            for a,b in zip(points,points[1:]):
                for p in (a,((a[0]+b[0])/2,(a[1]+b[1])/2),b):
                    heights=[origin[2]+np.dot(np.asarray(p)-origin[:2],grad) for poly,origin,grad in faces
                             if poly.distance(Point(p))<1e-7]
                    require(heights and max(abs(v-z) for v in heights)<1e-6,"Contour outside mesh or wrong Z")
                    z_error=max(z_error,max(abs(v-z) for v in heights))
    for i,line in enumerate(raw):
        expected=line.intersection(cover)
        saved=unary_union(upper.get(i,[]))
        require(expected.symmetric_difference(saved).length<1e-6,"Lost line or drawn across ground hole")
    sec=data["section"]
    a,b=(xyz[h] for h in sec["endpoints"])
    require(abs(math.dist(a[:2],b[:2])-sec["length_m"])<1e-6,"Section length")
    points=sec["distance_z"]
    require(abs(points[0][1]-a[2])<1e-7 and abs(points[-1][1]-b[2])<1e-7,"Section endpoints")
    z0=math.floor(min(z for _,z in points)*2)/2
    z1=math.ceil(max(z for _,z in points)*2)/2
    check_points(paths["Terrain_section"][0],[(1370+x/sec["length_m"]*550,1240-(z-z0)/max(.5,z1-z0)*145)
                 for x,z in points],"Section profile")
    return dict(info,points=len(pts),facets=len(faces),whole_contours=len(raw),bed_contours=len(data["bed_contours"]),
                max_checked_elevation_error_m=float(z_error),section_m=sec["length_m"],tree_count=len(plan["trees"]),
                ground_m2=plan["ground_area_m2"],datum=data["datum"])


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("scene","dxf","plant_work","terrain_work","delivery"):
        parser.add_argument(key,type=Path)
    parser.add_argument("--survey-source",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    args=parser.parse_args()
    report=dict(planting=planting(read(args.scene),args.dxf,args.plant_work,args.delivery),
                terrain=terrain(args.terrain_work,args.delivery,args.survey_source))
    save(args.report,report)
    print(report)

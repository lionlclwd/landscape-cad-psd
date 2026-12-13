"""Construct contours and downhill vectors only inside registered survey triangles, then draw a layered sheet."""
import argparse
import math
from pathlib import Path

import ezdxf
from ezdxf.path import make_path
import numpy as np
from PIL import Image, ImageDraw
from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import linemerge, unary_union

from construction_planting import ROOT, fingerprint, read, save
from construction_board import CaseArt, label, project_sheet, raster, rect, stage_paths
from ground_relations import ground_contours
from planting_design import design_planting, resolve_settings, ring_shape, shape_loops


def surface(points,triangles,interval,breaklines=(),excluded=()):
    if not math.isfinite(interval) or interval<=0:
        raise ValueError("Contour interval must be positive")
    if any(len(v)!=3 or not np.isfinite(v).all() for v in points.values()):
        raise ValueError("Expected finite XYZ values in metres")
    if len({tuple(v[:2]) for v in points.values()})!=len(points):
        raise ValueError("Several elevations share the same XY")
    facets=[]
    faces=[]
    edges=set()
    for ids in triangles:
        p=np.array([points[h] for h in ids],dtype=float)
        if len(p)!=3 or len(set(ids))!=3:
            raise ValueError("Invalid triangle")
        xy=p[:,:2]
        shape=Polygon(xy)
        if shape.area<1e-8:
            raise ValueError("Degenerate survey triangle")
        g=np.linalg.solve(xy[1:]-xy[0],p[1:,2]-p[0,2])
        norm=np.linalg.norm(g)
        facets.append(dict(nodes=ids,center=xy.mean(axis=0).tolist(),gradient=g.tolist(),
                           slope_percent=100*norm,downhill=(-g/norm).tolist() if norm>1e-10 else None))
        faces.append(shape)
        edges.update(tuple(sorted((a,b))) for a,b in zip(ids,ids[1:]+ids[:1]))
    if not faces:
        raise ValueError("Supply the reviewed survey triangles")
    union=unary_union(faces)
    if sum(f.area for f in faces)-union.area>1e-6:
        raise ValueError("Survey triangles overlap")
    idx=STRtree(faces)
    for i,shape in enumerate(faces):
        for j in idx.query(shape,predicate="intersects"):
            if j<=i:
                continue
            contact=shape.intersection(faces[j])
            shared=set(triangles[i])&set(triangles[j])
            if (contact.length>1e-7 and len(shared)!=2) or (contact.geom_type=="Point" and len(shared)!=1):
                raise ValueError("Incompatible triangle edges or T junction")
    if any(tuple(sorted(b)) not in edges for b in breaklines):
        raise ValueError("A declared breakline must be an edge of the supplied mesh")
    if any(union.intersection(Polygon(r)).area>1e-8 for r in excluded):
        raise ValueError("Survey mesh crosses an excluded area")
    min_z=min(p[2] for p in points.values())
    max_z=max(p[2] for p in points.values())
    contours=[]
    for index in range(math.ceil((min_z-1e-9)/interval),math.floor((max_z+1e-9)/interval)+1):
        z=index*interval
        lines=[]
        for face in facets:
            vertices=[np.asarray(points[h]) for h in face["nodes"]]
            if all(abs(p[2]-z)<1e-9 for p in vertices):
                continue
            hits=set()
            for a,b in zip(vertices,vertices[1:]+vertices[:1]):
                if abs(a[2]-z)<1e-9:
                    hits.add(tuple(np.round(a[:2],8)))
                if abs(a[2]-z)>1e-9 and abs(b[2]-z)>1e-9 and (a[2]-z)*(b[2]-z)<0:
                    xy=a[:2]+(b[:2]-a[:2])*(z-a[2])/(b[2]-a[2])
                    hits.add(tuple(np.round(xy,8)))
            if len(hits)==2:
                lines.append(LineString(sorted(hits)))
        if lines:
            merged=unary_union(lines)
            merged=linemerge(merged) if merged.geom_type!="LineString" else merged
            for segment in getattr(merged,"geoms",[merged]):
                contours.append(dict(z_m=z,xy=list(map(list,segment.coords))))
    return dict(unit="m",points=points,triangles=facets,contours=contours,interval_m=interval,
                area_m2=union.area,bounds=list(union.bounds))


def from_cad(dxf,mapping):
    if fingerprint(dxf)!=mapping["dxf_sha256"]:
        raise ValueError("Survey DXF differs from its registration")
    doc=ezdxf.readfile(dxf)
    note=doc.entitydb[mapping["unit_note"]].plain_text()
    if any(term not in note for term in ("单位为米",mapping["crs"],mapping["datum"])):
        raise ValueError("Survey units, coordinate system or elevation datum differ")
    marks=list(doc.modelspace().query(f'INSERT[layer=="{mapping["layer"]}"]'))
    tree=STRtree([Point(e.dxf.insert.x,e.dxf.insert.y) for e in marks])
    xyz={}
    for h,t in mapping["points"].items():
        mark,text=doc.entitydb[h],doc.entitydb[t]
        if (mark.dxftype()!="INSERT" or mark.dxf.name!=mapping["mark_block"] or text.dxftype()!="TEXT" or
                text.dxf.layer!=mapping["layer"] or mark.dxf.layer!=mapping["layer"]):
            raise ValueError(f"Unexpected elevation mark or source text {h}/{t}")
        nearby=tree.query(Point(text.dxf.insert.x,text.dxf.insert.y),predicate="dwithin",distance=2.5)
        if [marks[i].dxf.handle for i in nearby]!=[h]:
            raise ValueError("Ambiguous surveyed text "+t)
        xyz[h]=[mark.dxf.insert.x,mark.dxf.insert.y,float(text.plain_text())]
    result=surface(xyz,mapping["triangles"],mapping["interval_m"],mapping.get("breaklines",[]),mapping.get("excluded",[]))
    interior=[Polygon([xyz[h][:2] for h in f["nodes"]]).buffer(-1e-6) for f in result["triangles"]]
    constraints=set(mapping.get("avoid_line_layers",[]))
    for e in doc.modelspace():
        if e.dxf.layer not in constraints or e.dxftype() not in ("LINE","LWPOLYLINE","POLYLINE","ARC","CIRCLE","SPLINE"):
            continue
        path=make_path(e)
        vertices=[(v.x,v.y) for v in path.control_vertices()]
        if len(vertices)<2 or not LineString(vertices).envelope.intersects(box(*result["bounds"])):
            continue
        line=LineString([(v.x,v.y) for v in path.flattening(.003,segments=4)])
        if any(line.intersects(face) for face in interior):
            raise ValueError(f"Survey mesh crosses mapped line {e.dxf.handle} on {e.dxf.layer}")
    if mapping.get("section"):
        result["section"]=section_profile(result,*mapping["section"])
    return dict(result,project_sha256=mapping["project_sha256"],dxf_sha256=mapping["dxf_sha256"],
                description=mapping["description"],text_handles=mapping["points"],datum=mapping["datum"],crs=mapping["crs"],
                checked_line_layers=sorted(constraints))


def section_profile(surface_data,start,end):
    points=surface_data["points"]
    route=LineString([points[h][:2] for h in (start,end)])
    if route.length==0:
        raise ValueError("Section has zero length")
    samples={}
    covered=[]
    for f in surface_data["triangles"]:
        p=points[f["nodes"][0]]
        shape=Polygon([points[h][:2] for h in f["nodes"]])
        hit=route.intersection(shape)
        if hit.geom_type!="LineString" or hit.is_empty:
            continue
        covered.append(hit)
        for x,y in hit.coords:
            at=route.project(Point(x,y))
            z=p[2]+(x-p[0])*f["gradient"][0]+(y-p[1])*f["gradient"][1]
            key=round(at,6)
            if key in samples and abs(samples[key]-z)>1e-6:
                raise ValueError("Section discontinuity")
            samples[key]=z
    if abs(unary_union(covered).length-route.length)>1e-6:
        raise ValueError("Section crosses an unsurveyed area")
    return dict(endpoints=[start,end],length_m=route.length,distance_z=sorted(samples.items()))


def overlay(data,size,xy):
    im=Image.new("RGBA",size)
    draw=ImageDraw.Draw(im)
    for c in data["contours"]:
        draw.line([tuple(xy(p)) for p in c["xy"]],fill="white",width=4,joint="curve")
    for f in data["triangles"]:
        if f["downhill"] is None:
            continue
        center=np.array(f["center"])
        tri=Polygon([data["points"][h][:2] for h in f["nodes"]])
        lng=tri.boundary.distance(Point(center))*.72
        uv=np.array(f["downhill"])
        start=np.array(xy(center-lng*uv))
        end=np.array(xy(center+lng*uv))
        direction=(end-start)/max(1e-12,np.linalg.norm(end-start))
        normal=np.array([-direction[1],direction[0]])
        length=min(12,np.linalg.norm(end-start)*.3)
        draw.line([tuple(start),tuple(end)],fill="#38483F",width=3)
        draw.polygon([tuple(end),tuple(end-length*direction+normal*length*.36),
                      tuple(end-length*direction-normal*length*.36)],fill="#38483F")
    return im


def cad_export(data,path):
    doc=ezdxf.new("R2013")
    doc.units=6
    for layer,color in (("SURVEY_POINTS",7),("EXISTING_TIN",8),("EXISTING_CONTOURS",3),("SURVEY_LABELS",7)):
        doc.layers.new(layer,dxfattribs={"color":color})
    model=doc.modelspace()
    for h,p in data["points"].items():
        model.add_point(p,dxfattribs={"layer":"SURVEY_POINTS"})
        model.add_text(f"{h}  {p[2]:.2f} m",dxfattribs={"height":.29,"layer":"SURVEY_LABELS","insert":p})
    for f in data["triangles"]:
        model.add_3dface([data["points"][h] for h in f["nodes"]],dxfattribs={"layer":"EXISTING_TIN"})
    for c in data["contours"]:
        model.add_lwpolyline(c["xy"],dxfattribs={"layer":"EXISTING_CONTOURS","elevation":c["z_m"]})
    if "planting" in data:
        for layer,color in (("PROPOSED_BEDS",3),("PROPOSED_CROWNS",94),("BED_CONTOURS",5)):
            doc.layers.new(layer,dxfattribs={"color":color})
        for row in data["planting"]["ground"]:
            h=model.add_hatch(dxfattribs={"layer":"PROPOSED_BEDS"})
            for ring in row["loops"]:
                h.paths.add_polyline_path(ring,is_closed=True)
        for t in data["planting"]["trees"]:
            model.add_circle(t["center"],t["r"],dxfattribs={"layer":"PROPOSED_CROWNS"})
        for c in data["bed_contours"]:
            model.add_lwpolyline(c["xy"],dxfattribs={"layer":"BED_CONTOURS","elevation":c["z_m"]})
    doc.set_modelspace_vport(height=(data["bounds"][3]-data["bounds"][1])*1.45,
                             center=((data["bounds"][0]+data["bounds"][2])/2,(data["bounds"][1]+data["bounds"][3])/2))
    doc.saveas(path)
    reread=ezdxf.readfile(path)
    audit=reread.audit()
    if audit.errors or audit.fixes or len(reread.modelspace().query("3DFACE"))!=len(data["triangles"]):
        raise ValueError("Terrain DXF failed readback")


def add_exercise(data,options):
    domain=unary_union([Polygon([data["points"][h][:2] for h in f["nodes"]]) for f in data["triangles"]])
    row=dict(name="G01",loops=shape_loops(domain))
    settings=resolve_settings(options,options["style"],scale=200)
    plan=design_planting({"site":[row],"planting":[row]},[],domain.bounds,1,settings)
    faces={r["name"].split()[0]:ring_shape(r["loops"]) for r in plan["ground"]}
    data["planting"]=plan
    data["bed_contours"]=ground_contours(data,data["project_sha256"],faces)


def terrain_sheet(data,out,dest,icc):
    job=project_sheet(out,dest,"新城-实测点地形彩平",[2110,1460],200,icc)
    colors=next(r["render_preset"] for r in read(ROOT/"references/style-profiles.json")["profiles"]
                if r["id"]=="terrain_narrative")
    west,south,east,north=data["bounds"]
    ppm=200/25.4*1000/200
    xy=lambda p:[155+(p[0]-west)*ppm,330+(north-p[1])*ppm]
    mask=overlay(data,tuple(job["size"]),xy)
    draw=ImageDraw.Draw(mask)
    if data.get("section"):
        section=data["section"]
        a,b=(np.array(xy(data["points"][h])) for h in section["endpoints"])
        for start in np.arange(0,1,.035):
            draw.line([tuple(a+(b-a)*v) for v in (start,min(1,start+.02))],fill="#765C47",width=2)
        job["texts"]+=[label("A",a[0]-34,a[1]+8,9),label("A′",b[0]-38,b[1]-12,9),
                       label("A—A′　现状剖面",1320,1020,13)]
        values=section["distance_z"]
        z0=math.floor(min(z for _,z in values)*2)/2
        z1=math.ceil(max(z for _,z in values)*2)/2
        def profile_xy(x,z):
            return (1370+x/section["length_m"]*550,1240-(z-z0)/max(.5,z1-z0)*145)
        draw.line([(1370,1080),(1370,1240),(1920,1240)],fill="#69796D",width=2)
        draw.line([profile_xy(x,z) for x,z in values],fill="#765C47",width=4,joint="curve")
        job["paths"].append(dict(name="Terrain_section",lines=[[profile_xy(x,z) for x,z in values]]))
        job["texts"] += [label(f"{z0:.1f}",1315,1246,7),label(f"{z1:.1f}",1315,1102,7),
                         label("0 m",1365,1290,8),label(f"{section['length_m']:.2f} m",1830,1290,8),
                         label("纵轴为原图高程（m）",1365,1362,8)]
    faces=[]
    for i,f in enumerate(data["triangles"]):
        loop=[xy(data["points"][h]) for h in f["nodes"]]
        faces.append(dict(name="实测三角面 "+str(i+1),loops=[loop],color=colors["site_base_hex"]))
    for h,p in data["points"].items():
        x,y=xy(p)
        draw.ellipse((x-6,y-6,x+6,y+6),fill="#293D34")
        job["texts"].append(label(f"{p[2]:.2f}",x+12,y-10,10))
    for f in data["triangles"]:
        x,y=xy(f["center"])
        job["texts"].append(label(f"{f['slope_percent']:.1f}%",x+12,y+23,7))
    occupied=[box(t["x"]-3,t["y"]-27,t["x"]+65,t["y"]+5) for t in job["texts"]]
    for c in data["contours"]:
        line=LineString([xy(p) for p in c["xy"]])
        for fraction in (.26,.67,.49,.07,.95):
            point=line.interpolate(fraction,normalized=True)
            for offset in (24,-10,45,-30):
                x,y=point.x+3,point.y+offset
                area=box(x-3,y-18,x+62,y+6)
                if not any(area.intersects(a) for a in occupied):
                    job["texts"].append(label(f"{c['z_m']:.2f} m",x,y,7))
                    occupied.append(area)
                    break
            else:
                continue
            break
    job["layers"]=[dict(name="背景",children=[rect("纸面",0,0,*job["size"],colors["paper_bg_hex"])]),
        dict(name="实测三角面",children=faces),dict(name="地形等高线与坡向",children=[raster(mask,out/"terrain.png","等高线与下坡箭头")])]
    job["edit_shape"]=dict(group="实测三角面",name=faces[0]["name"])
    for j,c in enumerate(data["contours"],1):
        job["paths"].append(dict(name=f"Contour_{j}_{c['z_m']:.2f}",lines=[[xy(p) for p in c["xy"]]]))
    job["texts"]+=[label("林下配植与地形等高线",80,105,25),label(f"新城测量底图　/　1∶200　/　等高距 {data['interval_m']:.2f} m",85,172,12),
       label("原测点与现状地形",108,255,14),label("高程依据",1400,370,15),
       label(f"{len(data['points'])} 个原图测点　/　{data['datum']}",1400,450,10),
       label("白线为等高线，箭头指向低处。",1400,587,10),label("坡度按高差与水平距离计算。",1400,667,10),
       label(data["crs"],1400,515,10),label("CAD Y ↑",1870,167,12)]
    if "planting" in data:
        plan=data["planting"]
        art=CaseArt(plan["settings"]["style"],200)
        def right(p):
            x,y=xy(p)
            return [x+655,y]
        bed_layers=[]
        for r in plan["ground"]:
            item=dict(name=r["name"],color=r["color"],loops=[[right(p) for p in loop] for loop in r["loops"]])
            if r.get("bezier_loops"):
                item["bezier_loops"]=[[sum((right(k[i:i+2]) for i in (0,2,4)),[]) for k in ring] for ring in r["bezier_loops"]]
            bed_layers.append(item)
        job["layers"].append(dict(name="方案地被",children=bed_layers))
        overlay_image=Image.new("RGBA",tuple(job["size"]))
        linework=ImageDraw.Draw(overlay_image)
        for i,c in enumerate(data["bed_contours"],1):
            coords=[right(p) for p in c["xy"]]
            linework.line([tuple(v) for v in coords],fill="white",width=3)
            job["paths"].append(dict(name=f"BedContour_{i}_{c['z_m']:.2f}",lines=[coords]))
        job["layers"].append(dict(name="地被内等高线",children=[raster(overlay_image,out/"bed-contours.png","沿地形裁入地被")]))
        stems=[]
        crowns=[]
        for t in plan["trees"]:
            x,y=right(t["center"])
            radius=t["r"]*ppm
            side=max(1,round(radius*2))
            motif=t["style_asset_id"]
            turn=t["motif_index"]%4
            im,alpha=art.glyph(motif,side,turn)
            layer=raster(im,out/(t["handle"]+".png"),t["handle"]+" "+t["species"],round(x-side/2),round(y-side/2))
            layer["layer_opacity"]=alpha
            crowns.append(layer)
            stems.append([[x-radius,y],[x,y],[x+radius,y]])
        if crowns:
            job["layers"].append(dict(name="地被上方案树",children=crowns))
            job["paths"].append(dict(name="Study_centers",lines=stems))
            job.update(tree_count=len(crowns),tree_group="地被上方案树")
        job["texts"]+=[label("地被、等高线与树冠",765,255,14),label("同一测区的配植练习",765,1050,12),
            label(f"麦冬 {plan['ground_area_m2']:.1f} m²　/　方案树 {len(crowns)} 株",765,1110,10),
            label("苗木冠幅取自安康参考苗木表。",765,1175,9)]
        tally={}
        for t in plan["trees"]:
            k=(t["species"],t["crown_m"])
            tally[k]=tally.get(k,0)+1
        for n,((species,crown),count) in enumerate(tally.items()):
            job["texts"].append(label(f"{species}　{count} 株　冠幅 {crown:.2f} m",765,1240+n*58,9))
    job["layers"].append(dict(name="实尺",children=[rect("5 m",90,1350,90+5*ppm,1356,"37483E")]))
    job["texts"].append(label("5 m",90,1398,10))
    stage_paths(job,out)
    cad_export(data,dest/"新城-实测地形核对.dxf")


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dxf",type=Path)
    ap.add_argument("work",type=Path)
    ap.add_argument("delivery",type=Path)
    ap.add_argument("--mapping",type=Path,default=ROOT/"references/xincheng-survey-patch.json")
    ap.add_argument("--icc",type=Path,default=Path("C:/Windows/System32/spool/drivers/color/sRGB Color Space Profile.icm"))
    a=ap.parse_args()
    mapping=read(a.mapping)
    result=from_cad(a.dxf,mapping)
    if options:=mapping.get("exercise"):
        add_exercise(result,options)
    terrain_sheet(result,a.work.resolve(),a.delivery.resolve(),a.icc)
    save(a.work/"terrain.json",result)

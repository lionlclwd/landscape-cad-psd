"""Draw the surveyed planting positions and the verified construction curves, and stage an editable Photoshop sheet."""
import argparse
from collections import Counter
from functools import lru_cache
import hashlib
import math
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw
from shapely.geometry import Point, Polygon, box

from construction_planting import DEFAULT, ROOT, read, save
from ground_relations import construction_faces, ground_contours
from crown_sources import read_source_layers
from style_asset_cases import BUNDLE, INDEX, ground_palette, select_case
from trained_plan_assets import crown_image, displayed_crown


def rect(name,x,y,r,b,color):
    return dict(name=name,loops=[[[x,y],[r,y],[r,b],[x,b]]],color=color)


def label(text,x,y,pt=12,color="263C34"):
    return dict(text=text,x=x,y=y,pt=pt,font="NotoSansSC-Medium",color=color)


def raster(image,file,name,left=0,top=0):
    image.save(file,compress_level=2)
    return dict(name=name,file=str(file),left=left,top=top)


def intersects(a,b):
    return a[0]<=b[2] and a[2]>=b[0] and a[1]<=b[3] and a[3]>=b[1]


def ground_color(r,colors):
    return colors["site_base_hex"] if r.get("annotation",{}).get("label","").startswith("草坪") else colors["planting_hex"]


def stage_paths(job,out):
    def counts(items):
        result=Counter()
        for row in items:
            if "children" in row:
                result["groups"]+=1
                result.update(counts(row["children"]))
            else:
                result["shapes" if "loops" in row else "pixels"]+=1
        return result
    tally=counts(job["layers"])
    tally["groups"]+=1
    tally["texts"]=len(job["texts"])
    job["expected"]={k:tally[k] for k in ("groups","texts","pixels","shapes")}
    job["staged_layer_count"]=True
    save(out/"job.json",job)


def project_sheet(out,dest,stem,size,dpi,icc):
    for folder in (out,dest):
        folder.mkdir(parents=True,exist_ok=True)
    targets=[dest/(stem+ext) for ext in (".psd",".png")]
    if any(p.exists() for p in [*targets,out/"stage.psd"]):
        raise FileExistsError("Choose fresh output folders for this drawing")
    return dict(size=size,dpi=dpi,icc=str(icc),profile="sRGB IEC61966-2.1",stage=str(out/"stage.psd"),
                before=str(out/"before.png"),output=str(targets[0]),preview=str(targets[1]),type_group="图名与说明",
                document_title=stem,paths=[],texts=[],layers=[])


class CaseArt:
    def __init__(self,style,scale):
        self.case=select_case(style,scale)
        if not self.case["sheet"]:
            raise ValueError("This sheet uses a reviewed CASE with registered shrub and lawn samples")
        catalog=read(BUNDLE/"catalog.json")
        self.ids=self.case["large_crowns"]
        self.records={}
        for r in catalog["trees"]:
            if r["id"] in self.case["allowed"]:
                self.records[r["id"]]=dict(r,file=str(BUNDLE/r["file"]),source=str(ROOT.parent/r["source"]))
        self.alpha=read_source_layers(self.records.values(),check_pixels=True)
        profile=next(p for p in read(ROOT/"references/style-profiles.json")["profiles"] if p["id"]==style)
        self.colors,_=ground_palette(self.case,profile["render_preset"])
        tile=read(INDEX)["tiles"][self.case["roles"]["SHRUB"]["tile"]]
        self.shrub=Image.open(BUNDLE/tile["file"]).convert("RGB")

    def motif(self,t):
        h=int.from_bytes(hashlib.sha256(t["species"].encode()).digest()[:4],"big")
        return "SHRUB" if t["kind"]=="accent_shrub" else self.ids[h%len(self.ids)]

    @lru_cache(maxsize=768)
    def glyph(self,asset,diameter,turn):
        if asset=="SHRUB":
            im=self.shrub.resize((diameter,diameter),Image.Resampling.NEAREST).convert("RGBA")
            mask=Image.new("L",im.size)
            ImageDraw.Draw(mask).ellipse((0,0,diameter-1,diameter-1),fill=255)
            im.putalpha(mask)
            return im,255
        return crown_image(self.records[asset]["file"],diameter,turn),self.alpha[asset]


def overview(scene,art,out,dest):
    pts=[p for zone in scene["sections"].values() for p in zone]
    west=min(p[0] for p in pts)-12
    north=max(p[1] for p in pts)+12
    east=max(p[0] for p in pts)+12
    south=min(p[1] for p in pts)-12
    ppm=2.5
    xy=lambda p:((p[0]-west)*ppm,(north-p[1])*ppm)
    size=(math.ceil((east-west)*ppm),math.ceil((north-south)*ppm))
    canvas=Image.new("RGBA",size,"#E9EBE6")
    draw=ImageDraw.Draw(canvas)
    for row in sorted(scene["ground"],key=lambda r:-(r["area_m2"] or 0)):
        loops=[[xy(p) for p in ring["points"]] for ring in row["rings"]]
        if row["fill"]:
            x0,y0,x1,y1=map(round,(*xy((row["bounds"][0],row["bounds"][3])),*xy((row["bounds"][2],row["bounds"][1]))))
            x0,y0,x1,y1=max(0,x0-2),max(0,y0-2),min(size[0],x1+3),min(size[1],y1+3)
            if x1<=x0 or y1<=y0:
                continue
            mask=Image.new("1",(x1-x0,y1-y0))
            for loop in loops:
                ring=Image.new("1",mask.size)
                ImageDraw.Draw(ring).polygon([(x-x0,y-y0) for x,y in loop],fill=1)
                mask=ImageChops.logical_xor(mask,ring)
            canvas.paste("#"+ground_color(row,art.colors),(x0,y0,x1,y1),mask)
        for loop in loops:
            draw.line(loop,fill="white",width=1)
    for t in sorted(scene["plants"],key=lambda p:p["diameter_m"]):
        size_px=max(1,round(t["diameter_m"]*ppm))
        im,alpha=art.glyph(art.motif(t),size_px,int(t["handle"],16)%4)
        x,y=xy(t["xy"])
        canvas.alpha_composite(displayed_crown(im,alpha),(round(x-size_px/2),round(y-size_px/2)))
    canvas.convert("RGB").save(dest/"ZW-四分区配植总览.png")
    return canvas,xy


def create(scene,out,dest,cfg,icc,center,terrain=None):
    if scene["dwg_sha256"]!=cfg["dwg_sha256"]:
        raise ValueError("The registered project and planting sheet differ")
    if terrain and (terrain["project_sha256"]!=scene["dwg_sha256"] or terrain.get("unit")!=scene["unit"]):
        raise ValueError("Terrain and planting must belong to the same registered project and use metres")
    dpi=200
    x0,y0,x1,y1=98,360,2280,1885
    ppm=dpi/25.4*1000/cfg["detail_scale"]
    west=center[0]-(x1-x0)/2/ppm
    north=center[1]+(y1-y0)/2/ppm
    xy=lambda p:[x0+(p[0]-west)*ppm,y0+(north-p[1])*ppm]
    window=[west,north-(y1-y0)/ppm,west+(x1-x0)/ppm,north]
    sections=[n for n,poly in enumerate(scene["sections"].values()) if Polygon(poly).covers(Point(center))]
    if not sections:
        raise ValueError("The detail centre must be inside a registered construction section")
    section="、".join("一二三四"[n] for n in sections)
    if terrain and not box(*terrain["bounds"]).intersects(box(*window)):
        raise ValueError("The registered terrain lies outside the selected detail")
    job=project_sheet(out,dest,"ZW-植物施工图转绘彩平",[3307,2339],dpi,icc)
    sel=CaseArt(cfg["style"],cfg["detail_scale"])
    colors=sel.colors
    full,index_xy=overview(scene,sel,out,dest)
    paper="F8F7F1"
    job["layers"].append(dict(name="图纸",children=[rect("纸面",0,0,*job["size"],paper),
        rect("底图参照待补区域",x0,y0,x1,y1,"E9EBE6")]))
    fill=[]
    ink=Image.new("RGBA",(x1-x0,y1-y0))
    black=Image.new("RGB",ink.size,"white")
    mark=ImageDraw.Draw(black)
    stroke=ImageDraw.Draw(ink)
    local=lambda p:tuple(a-b for a,b in zip(xy(p),(x0,y0)))
    curves=[]
    open_paths=[]
    for r in sorted(scene["ground"],key=lambda g:-(g["area_m2"] or 0)):
        if not intersects(r["bounds"],window):
            continue
        loops=[[xy(p) for p in ring["points"]] for ring in r["rings"]]
        for ring in r["rings"]:
            pts=[local(p) for p in ring["points"]]
            stroke.line(pts,fill="white",width=3)
            mark.line(pts,fill="#26332D",width=2)
        if r["fill"]:
            knots=[[sum((xy(k[i:i+2]) for i in (0,2,4)),[]) for k in ring["knots"]] for ring in r["rings"]]
            title=r["handle"]+" "+r.get("annotation",{}).get("label","原图种植面")
            fill.append(dict(name=title,loops=loops,bezier_loops=knots,color=ground_color(r,colors)))
            curves.append(r["handle"])
        else:
            open_paths.extend(loops)
    if fill:
        job["layers"].append(dict(name="施工种植面 · 原图弧线",children=fill))
        job["edit_shape"]=dict(group="施工种植面 · 原图弧线",name=fill[0]["name"])
    job["layers"].append(dict(name="施工边界",children=[raster(ink,out/"edges.png","原 CAD 地被线",x0,y0)]))
    if open_paths:
        job["paths"].append(dict(name="Ground_reference",lines=open_paths))
    if terrain:
        faces=construction_faces([r for r in scene["ground"] if intersects(r["bounds"],window)])
        visible={h:p.intersection(box(*window)) for h,p in faces.items()}
        clipped=ground_contours(terrain,scene["dwg_sha256"],visible)
        if clipped:
            mask=Image.new("RGBA",ink.size)
            lines=ImageDraw.Draw(mask)
            for i,c in enumerate(clipped,1):
                lines.line([local(p) for p in c["xy"]],fill="white",width=3)
                job["paths"].append(dict(name=f"BedContour_{i}_{c['z_m']:.2f}",lines=[[xy(p) for p in c["xy"]]]))
            job["layers"].append(dict(name="地被内等高线",children=[raster(mask,out/"contours.png","同项目等高线",x0,y0)]))
        save(out/"ground-contours.json",clipped)
    layers={"accent_shrub":[],"tree":[],"retained":[]}
    stems=[]
    records=[]
    for t in sorted(scene["plants"],key=lambda p:p["diameter_m"]):
        x,y=xy(t["xy"])
        if not (x0<=x<x1 and y0<=y<y1):
            continue
        great=t["diameter_m"]*ppm
        radius=great/2
        d=max(1,round(great))
        asset=sel.motif(t)
        turn=int(t["handle"],16)%4
        im,alpha=sel.glyph(asset,d,turn)
        path=out/f"{asset}-{d}-{turn}.png"
        if not path.exists():
            im.save(path)
        name=t["handle"]+" "+t["layer"]
        row=dict(name=name,file=str(path),left=round(x-d/2),top=round(y-d/2),layer_opacity=alpha)
        layers[t["kind"]].append(row)
        records.append(dict(handle=t["handle"],asset=asset,diameter=d,xy_px=[x,y],left=row["left"],top=row["top"],
                            file=str(path),opacity=alpha,stock_row=t["stock_row"],name=name))
        stems.append([[x-radius,y],[x,y],[x+radius,y]])
        bx,by=x-x0,y-y0
        mark.ellipse((bx-radius,by-radius,bx+radius,by+radius),outline="#354339",width=2 if t["kind"]=="tree" else 1)
        mark.line((bx-3,by,bx+3,by),fill="black")
        mark.line((bx,by-3,bx,by+3),fill="black")
    for kind,title in (("accent_shrub","点缀灌木"),("tree","乔木单株"),("retained","保留植物")):
        if layers[kind]:
            job["layers"].append(dict(name=title,children=layers[kind]))
    if stems:
        job["paths"].append(dict(name="Plant_centers",lines=stems))
    if layers["tree"]:
        job.update(tree_group="乔木单株",tree_count=len(layers["tree"]))
    # Paper margins clip any native vector or crown that continues across the detail viewport.
    job["layers"].append(dict(name="取景框",children=[rect("上裁口",0,0,3307,y0,paper),rect("下裁口",0,y1,3307,2339,paper),
        rect("左裁口",0,y0,x0,y1,paper),rect("右裁口",x1,y0,3307,y1,paper)]))
    ix0,iy0=index_xy((window[0],window[3]))
    ix1,iy1=index_xy((window[2],window[1]))
    ImageDraw.Draw(full).rectangle((ix0,iy0,ix1,iy1),outline="#354E44",width=13)
    full.thumbnail((883,1500),Image.Resampling.LANCZOS)
    job["layers"].append(dict(name="全区索引",children=[raster(full,out/"index.png","同稿缩绘与取景位置",2390,359)]))
    counts=Counter(r["kind"] for r in scene["plants"])
    membership=scene["tree_ground"]["plants"]
    rooted=sum(membership[r["handle"]]["location"]=="inside" for r in records)
    job["texts"]=[label("植物种植施工图转绘",95,159,26),label("ZW　/　湿地区植物配置",100,235,14),
        label(f"分区{section}局部　　1∶{cfg['detail_scale']}",98,325,12),label("四分区总平索引",2390,325,12),
        label(f"局部 {len(stems)} 个植物点位　·　{len(fill)} 个闭合种植面",98,1984,13),
        label("乔木按苗木表冠幅或原块图示直径绘制　　白线为原 CAD 地被边界",98,2054,11),
        label(f"{rooted} 个点位落在单一地被面内。树冠跨界按原位保留。中性底色处的场地外参待补。",98,2164,10),
        label(f"全区乔木 {counts['tree']}　点缀灌木 {counts['accent_shrub']}　保留 {counts['retained']}",2340,1984,10),
        label(f"{sel.case['sheet']} 原板　/　CASE {sel.case['case'].upper()}",2340,2066,10),
        label("CAD Y ↑",2980,242,13)]
    bar=rect("20 m 比例尺",x1-20*ppm-24,y1+54,x1-24,y1+61,"364D43")
    job["layers"].append(dict(name="比例尺",children=[bar]))
    job["texts"].append(label("20 m",x1-125,y1+109,10))
    black.save(dest/"ZW-同位置施工线稿.png",dpi=(dpi,dpi))
    stage_paths(job,out)
    save(out/"register.json",dict(dwg_sha256=scene["dwg_sha256"],case=sel.case["id"],window=window,ppm=ppm,
         frame=[x0,y0,x1,y1],plants=records,ground_ids=curves,source_xrefs=scene["xrefs"],
         tree_ground={r["handle"]:membership[r["handle"]] for r in records}))
    return job


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("scene",type=Path)
    ap.add_argument("work",type=Path)
    ap.add_argument("delivery",type=Path)
    ap.add_argument("--mapping",type=Path,default=DEFAULT)
    ap.add_argument("--center",type=float,nargs=2,default=[509696,3228322])
    ap.add_argument("--icc",type=Path,default=Path("C:/Windows/System32/spool/drivers/color/sRGB Color Space Profile.icm"))
    ap.add_argument("--terrain",type=Path)
    args=ap.parse_args()
    create(read(args.scene),args.work.resolve(),args.delivery.resolve(),read(args.mapping),args.icc,args.center,
           read(args.terrain) if args.terrain else None)

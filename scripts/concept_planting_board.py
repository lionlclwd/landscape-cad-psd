"""Prepare independently editable grading and planting alternatives for a reviewed site boundary."""
import argparse
from collections import Counter, defaultdict
import math
from pathlib import Path
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import Point, Polygon, LineString, box
from shapely.ops import unary_union

from construction_board import CaseArt, label, project_sheet, raster, rect, stage_paths
from construction_planting import ROOT, read, save
from concept_grading import Parcel
from offline_grading import REFS, area_record, generate_option, read_library
from ground_relations import construction_faces
from site_details import line_parts


DPI=150
SIZE=(2480,3508)
PAPER="FBFAF6"
INK="263C33"
MUTED="546557"
RULE="A8B19F"


def stock_book(scene):
    chosen={"朴树":2,"香樟":10,"红果冬青":9}
    lots={r["row"]:r for r in scene["lots"]}
    stock={}
    for name,k in chosen.items():
        v=lots[k]
        if v["name"]!=name:
            raise ValueError(f"Stock row {k} differs")
        stock[name]=dict(crown_m=v["crown_cm"]/100,height_m=v["height_cm"]/100,source=f"ZW 点景大乔表 {k}")
    book=read(ROOT/"references/planting-stock.json")["grades"]
    for name,k in (("桂花","AK35"),("紫薇","AK47")):
        v=book[k]
        stock[name]=dict(crown_m=float(np.mean(v["crown_m"])),height_m=float(np.mean(v["height_m"])),source=f"安康参考苗木表 {k}")
    return stock


def native_ring(points,xy):
    return [sum((list(xy(k[i:i+2])) for i in (0,2,4)),[]) for k in points]


def vector(name,controls,xy,color,open_rings=None,stroke=None):
    rings=[native_ring(r,xy) for r in controls]
    obj=dict(name=name,color=color,bezier_loops=rings,loops=[[k[2:4] for k in r] for r in rings])
    if stroke is not None:
        obj.update(stroke_px=stroke,open_rings=open_rings or [False]*len(rings))
    return obj


def sheet_map(parcel,scale):
    west,_,_,north=parcel.shape.bounds
    ppm=DPI/25.4*1000/scale
    return lambda p:(95+(p[0]-west)*ppm,315+(north-p[1])*ppm),ppm


def texture_bounds(shape,xy):
    w,s,e,n=shape.bounds
    x,y=xy((w,n))
    r,b=xy((e,s))
    return math.floor(x)-2,math.floor(y)-2,math.ceil(r)+3,math.ceil(b)+3


def tile_plate(tile,bounds):
    x0,y0,x1,y1=bounds
    size=tile.width
    # Mirror adjoining registered tiles so original pixels meet along each edge.
    x=np.arange(x0,x1)%(2*size)
    y=np.arange(y0,y1)%(2*size)
    x=np.minimum(x,2*size-1-x)
    y=np.minimum(y,2*size-1-y)
    return Image.fromarray(np.asarray(tile)[y[:,None],x])


def case_strata(tile):
    colors=np.asarray(tile).reshape(-1,3)
    order=np.argsort(colors@[.2126,.7152,.0722],kind="stable")
    colors=colors[order[(np.array([.965,.42,.025])*(len(order)-1)).astype(int)]]
    return [bytes(row).hex().upper() for row in colors]


def middle_glyph(tile,diameter,ball,inks):
    """Clip the selected board's shrub texture to a globular or natural shrub silhouette."""
    mask=Image.new("L",(diameter*3,diameter*3))
    pen=ImageDraw.Draw(mask)
    size=diameter*3-1
    if ball:
        pen.ellipse((0,0,size,size),fill=255)
    else:
        theta=np.linspace(0,math.tau,145)
        radius=(.93+.048*np.cos(7*theta)+.022*np.cos(4*theta+.8))*size*.5
        pen.polygon(list(zip(.5*size+radius*np.cos(theta),.5*size+radius*np.sin(theta))),fill=255)
    im=tile.resize(mask.size,Image.Resampling.NEAREST).convert("RGBA")
    if ball:
        # Retain the drawn outline of a clipped, regular crown at the printed scale.
        ImageDraw.Draw(im).ellipse((2,2,size-2,size-2),outline="#"+inks[-1],width=max(3,round(size*.055)))
    im.putalpha(mask)
    return im.resize((diameter,diameter),Image.Resampling.NEAREST)


def longitudinal_section(parcel,grade):
    point=parcel.at(.52,.50)
    span=parcel.span[0]*1.1
    full=LineString([point-span*parcel.along,point+span*parcel.along])
    routes=[LineString(a) for a in line_parts(full.intersection(parcel.shape))]
    route=max(routes,key=lambda a:a.length)
    positions=np.linspace(0,route.length,201)
    xy=np.array([route.interpolate(t).coords[0] for t in positions])
    return dict(length_m=route.length,endpoints=[list(route.coords[0]),list(route.coords[-1])],
                distance_z=np.column_stack([positions,grade.z(xy)]).tolist())


def draw_board(scene,cfg,pf,number,parcel,source,art,work,dest):
    clock=time.perf_counter()
    retained=[p for p in scene["plants"] if p["kind"]=="retained" and
              parcel.shape.distance(Point(p["xy"]))<=p["diameter_m"]/2]
    if retained:
        raise ValueError("This ZW plate requires the registered retained layer to be drawn; review the selected parcel")
    stock=stock_book(scene)
    lib=read_library(REFS/"planting-strata.json")
    lib["trees"]=stock
    settings=dict(style=cfg["style"],scale=cfg["scale"],interval=cfg["interval_m"],grid=.4,mix="plan",
                  basis_area_m2=cfg.get("basis_area_m2"),view_point=cfg.get("view_point"),ground_pattern=cfg.get("ground_pattern"))
    grade,beds,zones,joints,trees,middle,curves,drainage,metrics=generate_option(parcel,pf,lib,settings,retained)
    section=longitudinal_section(parcel,grade)
    generation_s=time.perf_counter()-clock
    xy,ppm=sheet_map(parcel,cfg["scale"])
    icc=Path("C:/Windows/System32/spool/drivers/color/sRGB Color Space Profile.icm")
    job=project_sheet(work,dest,f"{number}-{pf['title']}",list(SIZE),DPI,icc)
    tx=job["texts"]
    def text(s,x,y,pt=12,color=INK,**kwargs):
        t=label(s,x,y,pt,color)
        t.update(kwargs)
        tx.append(t)
    def group(name,rows):
        job["layers"].append(dict(name=name,children=rows))
    group("图纸",[rect("纸面",0,0,*SIZE,PAPER)])
    grass=vector("85B9B · 草坪与场地外缘",[r["knots"] for r in source["rings"]],xy,art.colors["site_base_hex"])
    group("方案草坪",[grass])
    under=[]
    edges=[]
    material=art.shrub
    inks=case_strata(material)
    for z in zones:
        name=f"{z['id']} {z['species']}"
        area=vector(name,z["knots"],xy,inks[min(2,z["tier"]-1)])
        under.append(area)
        if z["tier"]==2:
            bounds=texture_bounds(z["shape"],xy)
            tile=raster(tile_plate(material,bounds),work/(z["id"]+".png"),name+" · 原板灌木肌理",*bounds[:2])
            tile["clip_to_below"]=True
            under.append(tile)
    for bed in beds:
        edges.append(vector(bed["id"]+" · 外缘",bed["knots"],xy,"FFFFFF",stroke=2.2))
    for i,joint in enumerate(joints,1):
        edges.append(vector(f"{joint['bed']} · 品种共边 {i}",[joint["knots"]],xy,"FFFFFF",
                            open_rings=[not joint.get("closed",False)],stroke=1.25))
    group("地被与原色肌理",under)
    group("地被分界",edges)
    grouped=defaultdict(list)
    for c in curves:
        grouped[c["z_m"]].append(c)
    contour_layers=[]
    for level,items in grouped.items():
        principal=round(level/cfg["interval_m"])%5==0
        thickness=(2.8 if principal else 1.7)/ppm
        rings=[]
        for c in items:
            outline=LineString(c["xy"]).buffer(thickness/2,quad_segs=4).intersection(parcel.shape)
            for part in ([outline] if outline.geom_type=="Polygon" else getattr(outline,"geoms",[])):
                if part.geom_type=="Polygon" and part.area>1e-9:
                    rings.extend([[list(xy(p)) for p in r.coords[:-1]] for r in (part.exterior,*part.interiors)])
        contour_layers.append(dict(name=f"设计等高线 +{level:.2f} m",loops=rings,color="FFFFFF"))
        job["paths"].append(dict(name=f"Contour_{level:.2f}",lines=[[list(xy(p)) for p in c["xy"]] for c in items],
                                 curves=[dict(closed=c["closed"],knots=native_ring(c["knots"],xy)) for c in items]))
    group("设计等高线",contour_layers)
    job["linework_proof"]=dict(groups=["设计等高线"],file=str(work/"contours-off.png"))
    shrubs,balls=[],[]
    for t in middle:
        x,y=xy(t["xy"])
        d=round(t["crown_m"]*ppm)
        ball=t["form"]=="ball"
        im=middle_glyph(material,d,ball,inks)
        (balls if ball else shrubs).append(raster(im,work/(t["id"]+".png"),t["id"]+" "+t["species"],round(x-d/2),round(y-d/2)))
        t.update(diameter_px=d,asset="SHRUB")
    group("中层大灌木",shrubs)
    group("修剪造型球",balls)
    layers=[]
    locators=[]
    for i,t in enumerate(sorted(trees,key=lambda z:z["height_m"])):
        x,y=xy(t["xy"])
        radius=t["crown_m"]*ppm/2
        d=max(1,round(radius*2))
        key=art.motif({"kind":"tree","species":t["species"]})
        turn=int(t["id"][1:])%4
        im,alpha=art.glyph(key,d,turn)
        layer=raster(im,work/(t["id"]+".png"),t["id"]+" "+t["species"],round(x-d/2),round(y-d/2))
        layer["layer_opacity"]=alpha
        layers.append(layer)
        t.update(asset=key,turn=turn,diameter_px=d)
        locators.append([[x-radius,y],[x,y],[x+radius,y]])
    group("新配乔木",layers)
    job.update(tree_group="新配乔木",tree_count=len(trees),edit_shape=dict(group="地被与原色肌理",name=under[0]["name"]))
    job["paths"].append(dict(name="Design_tree_centers",lines=locators))
    editorial=[rect("页眉线",95,265,2380,268,RULE),rect("页脚线",95,3311,2380,3314,RULE)]
    text("ZW  /  湿地区分区一",95,92,14,MUTED)
    text(pf["title"],90,208,42,font="NotoSerifSC-SemiBold")
    text(f"方案 {number}　　1∶{cfg['scale']}",2380,190,17,align="right")
    right=1840
    text("场地竖向",right,515,20,font="NotoSerifSC-SemiBold")
    text(f"+{metrics['max_z_m']:.2f} m",right,635,31)
    text("方案最高点",right,701,11,MUTED)
    text("南端坡脚　±0.00 m",right,821,13)
    text(f"等高距　{cfg['interval_m']:.2f} m",right,900,13)
    editorial.append(rect("竖向与苗木分隔",right,984,2380,986,RULE))
    text("乔木配植",right,1105,20,font="NotoSerifSC-SemiBold")
    text("树种",right,1213,10,MUTED)
    text("冠幅",2150,1213,10,MUTED)
    text("株数",2375,1213,10,MUTED,align="right")
    counts=Counter(t["species"] for t in trees)
    for i,(name,n) in enumerate(sorted(counts.items(),key=lambda p:-stock[p[0]]["height_m"])):
        y=1302+i*91
        text(name,right,y,14)
        text(f"{stock[name]['crown_m']:.2f} m",2150,y,12)
        text(str(n),2375,y,14,align="right")
    text("中层灌木与造型球",right,1810,17,font="NotoSerifSC-SemiBold")
    tally=Counter(t["species"] for t in middle)
    for i,(name,n) in enumerate(tally.items()):
        y=1875+i*49
        text(name,right,y,11)
        text(f"{lib['middle_stock'][name]['crown_m']:.2f} m",2150,y,11)
        text(str(n),2375,y,11,align="right")
    text("林下地被与花境",right,2140,17,font="NotoSerifSC-SemiBold")
    areas=Counter()
    categories={"woodland":"林下分层地被","flower":"前中后三层花境","island":"团块式花境"}
    for z in zones:
        areas[z["mix"]]+=z["shape"].area
    for i,(kind,area) in enumerate(areas.items()):
        y=2220+i*64
        text(categories.get(kind,kind),right,y,11)
        text(f"{area:.0f} m²",2375,y,11,align="right")
    overlay=Image.new("RGBA",SIZE)
    pen=ImageDraw.Draw(overlay)
    aa,bb=[np.array(xy(p)) for p in section["endpoints"]]
    length=float(np.linalg.norm(bb-aa))
    unit=(bb-aa)/length
    for d in np.arange(0,length,33):
        pen.line([tuple(aa+unit*d),tuple(aa+unit*min(length,d+15))],fill="#536653",width=2)
    for s,pt,pos in zip(("A","A′"),(aa,bb),(-1,1)):
        p=pt+unit*pos*20
        text(s,p[0],p[1]+8,10,align="center")
    for key,p in (("foot",parcel.foot),("peak",metrics["peak"])):
        x,y=xy(p)
        pen.ellipse((x-10,y-10,x+10,y+10),fill="#FAFAEE",outline="#304536",width=2)
        pen.line([(x-5,y),(x+5,y)],fill="#304536",width=2)
        pen.line([(x,y-5),(x,y+5)],fill="#304536",width=2)
    text("±0.00",xy(parcel.foot)[0]-18,xy(parcel.foot)[1]+46,10,align="right",name="坡脚标高")
    px,py=xy(metrics["peak"])
    text(f"+{metrics['max_z_m']:.2f}",px+17,py-11,10,name="坡顶标高")
    # Select level labels on uncluttered curves. Their tops point uphill.
    taken=[Point(px,py).buffer(84),LineString([aa,bb]).buffer(25)]
    for t in [*trees,*middle]:
        taken.append(Point(xy(t["xy"])).buffer(t["crown_m"]*ppm/2+25))
    for level,items in grouped.items():
        if round(level/cfg["interval_m"])%3:
            continue
        for c in sorted(items,key=lambda row:-LineString(row["xy"]).length):
            line=LineString(c["xy"])
            if line.length<8:
                continue
            for fraction in (.37,.62,.21,.81,.49):
                p=line.interpolate(fraction,normalized=True)
                x,y=xy(p.coords[0])
                if parcel.shape.boundary.distance(p)<2.1 or any(a.distance(Point(x,y))<35 for a in taken):
                    continue
                gx,gy=grade.gradient(p.coords[0])
                text(f"+{level:.2f}",x,y+5,8,align="center",rotate_deg=math.degrees(math.atan2(gx,gy)),
                     name=f"等高线注记 {level:.2f}")
                taken.append(Point(x,y).buffer(65))
                break
            else:
                continue
            break
    text("A—A′  纵剖面",right,2465,18,font="NotoSerifSC-SemiBold")
    chart_x,chart_y,chart_w=1850,2785,512
    factor=chart_w/section["length_m"]
    profile=[(chart_x+d*factor,chart_y-z*factor*11) for d,z in section["distance_z"]]
    for z in (0,1,2,3):
        y=chart_y-z*factor*11
        pen.line([(chart_x,y),(chart_x+chart_w,y)],fill="#C0C6B6",width=1)
    pen.line(profile,fill="#354D3A",width=4,joint="curve")
    text("0 m",chart_x,chart_y+55,10,MUTED,name="剖面起点距离")
    text(f"{section['length_m']:.1f} m",2375,chart_y+55,10,MUTED,align="right",name="剖面终点距离")
    text("纵向放大 11 倍　·　每格高差 1 m",right,2930,9,MUTED)
    text("CAD Y ↑",right,3170,11,MUTED)
    bar_x,bar_y=95,3403
    for i in range(2):
        editorial.append(rect(f"比例尺 {i+1}",bar_x+i*5*ppm,bar_y,bar_x+(i+1)*5*ppm,bar_y+6,INK if i==0 else RULE))
    text("0",bar_x,3460,10,MUTED,name="图尺起点")
    text("10 m",bar_x+10*ppm,3460,10,MUTED,align="right",name="图尺终点")
    text(f"绿地 {parcel.shape.area:,.0f} m²　 /　方案乔木 {len(trees)} 株",610,3421,12)
    text("方案相对标高　·　南端坡脚为共同基准",2380,3421,11,MUTED,align="right")
    group("剖切与标高符号",[raster(overlay,work/"section.png","剖面、剖切线与标高点")])
    group("图尺与版面",editorial)
    stage_paths(job,work)
    report=dict(id=pf["id"],title=pf["title"],caption=pf["caption"],time_generate_s=generation_s,
                kind="design",datum="方案相对高程，南端坡脚 ±0.00 m",unit="m",project_sha256=scene["dwg_sha256"],
                parcel=cfg["parcel"],area_m2=parcel.shape.area,foot=parcel.foot.tolist(),case=art.case["id"],
                interval_m=cfg["interval_m"],metrics=metrics,drainage=drainage,section=section,
                contours=curves,bounds=list(parcel.shape.bounds),trees=trees,stock=stock,beds=[area_record(b) for b in beds],
                zones=[area_record(z) for z in zones],joints=joints,middle=middle)
    save(work/"design.json",report)


def compare(work,dest,cfg):
    width,height=2100,1600
    canvas=Image.new("RGB",(width,height),"#"+PAPER)
    pen=ImageDraw.Draw(canvas)
    def write(x,y,s,size,ink=INK,bold=False):
        f=ImageFont.truetype("msyhbd.ttc" if bold else "msyh.ttc",size)
        pen.text((x,y),s,font=f,fill="#"+ink)
    write(63,32,"同一块绿地的三种地形与配植",61,bold=True)
    first=read(work/cfg["options"][0]["id"]/"design.json")
    write(65,121,f"ZW 湿地区分区一　 /　{first['area_m2']:,.2f} m²　 /　等高距 {first['interval_m']:.2f} m",27,MUTED)
    pen.line((64,190,width-64,190),fill="#"+RULE,width=2)
    for i,pf in enumerate(cfg["options"]):
        letter=chr(65+i)
        data=read(work/pf["id"]/"design.json")
        job=read(work/pf["id"]/"job.json")
        x=64+i*668
        write(x,216,letter+"　"+pf["title"],41,bold=True)
        with Image.open(job["preview"]) as png:
            detail=png.crop((62,283,1786,3288)).resize((625,1090),Image.Resampling.LANCZOS)
            canvas.paste(detail,(x,302))
        balls=sum(t["form"]=="ball" for t in data["middle"])
        write(x,1405,f"乔木 {len(data['trees'])}　大灌木 {len(data['middle'])-balls}　造型球 {balls}",30)
        write(x,1460,f"最高点 +{data['metrics']['max_z_m']:.2f} m　 /　{len(data['zones'])} 个地被与花境分块",24,MUTED)
        write(x,1511,pf["caption"],23,MUTED)
    canvas.save(dest/"三套地形与苗木配植对照.png",optimize=True)


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    for name in ("scene","work","delivery"):
        ap.add_argument(name,type=Path)
    ap.add_argument("--options",type=Path,default=ROOT/"references/zw-grading-options.json")
    ap.add_argument("--compare",action="store_true")
    a=ap.parse_args()
    cfg=read(a.options)
    work,dest=a.work.resolve(),a.delivery.resolve()
    if a.compare:
        compare(work,dest,cfg)
    else:
        scene=read(a.scene)
        if scene["dwg_sha256"]!=cfg["project_sha256"] or scene["unit"]!="m":
            raise ValueError("Project or plan units differ")
        src=next(r for r in scene["ground"] if r["handle"]==cfg["parcel"])
        parcel=Parcel(construction_faces([src])[cfg["parcel"]])
        art=CaseArt(cfg["style"],cfg["scale"])
        for i,pf in enumerate(cfg["options"]):
            draw_board(scene,cfg,pf,chr(65+i),parcel,src,art,work/pf["id"],dest)

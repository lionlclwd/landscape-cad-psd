"""Export a registered planting review DXF and draw measured arc examples from the source entities."""
import argparse
from collections import Counter
import math
from pathlib import Path

import ezdxf
from ezdxf.addons import Importer
from PIL import Image, ImageDraw, ImageFont

from construction_planting import DEFAULT, fingerprint, read, save


def export_cad(scene,source,cfg,file):
    doc=ezdxf.new("R2013")
    doc.units=4
    model=doc.modelspace()
    doc.appids.new("ZW_SOURCE")
    doc.styles.new("ZW_TEXT",dxfattribs={"font":"simhei.ttf"})
    layer_names={"tree":"ZW-TREE","accent_shrub":"ZW-SHRUB","retained":"ZW-EXISTING"}
    for name in [*layer_names.values(),"ZW-GROUND","ZW-CHECK","ZW-GRID","ZW-LABEL","ZW-STOCK","ZW-SECTIONS"]:
        doc.layers.new(name,dxfattribs={"color":7})
    doc.layers.get("ZW-GRID").off()
    doc.layers.get("ZW-SECTIONS").off()
    doc.layers.get("ZW-LABEL").off()
    def text(value,where,height,layer):
        return model.add_text(value,dxfattribs=dict(insert=where,height=height,layer=layer,style="ZW_TEXT"))
    def tag(e,*values):
        e.set_xdata("ZW_SOURCE",[(1000,str(v)) for v in values])
    def cad(p):
        return tuple(a/cfg["model_to_m"] for a in p[:2])
    for kind,layer in layer_names.items():
        b=doc.blocks.new("SYM-"+layer)
        b.add_circle((0,0),.5)
        b.add_line((-.09,0),(.09,0))
        b.add_line((0,-.09),(0,.09))
        if kind=="retained":
            b.add_circle((0,0),.42)
    for p in scene["plants"]:
        layer=layer_names[p["kind"]]
        d=p["diameter_m"]/cfg["model_to_m"]
        block=model.add_blockref("SYM-"+layer,cad(p["xy"]),dxfattribs=dict(layer=layer,xscale=d,yscale=d))
        tag(block,p["handle"],p["layer"],p["block"],"stock row "+str(p["stock_row"]) if p["stock_row"] else "CAD symbol")
    importer=Importer(source,doc)
    invalid=set(scene["stats"]["invalid_fill"])
    for e in source.modelspace():
        if e.dxf.layer!=cfg["ground_layer"] or e.dxftype() not in ("HATCH","LWPOLYLINE","SPLINE"):
            continue
        importer.import_entity(e,model)
        target=model[-1]
        target.dxf.layer="ZW-CHECK" if e.dxf.handle in invalid else "ZW-GROUND"
        target.dxf.color=256
        if target.dxftype()=="HATCH":
            for ring in target.paths:
                ring.source_boundary_objects.clear()
        tag(target,e.dxf.handle,e.dxftype())
    importer.finalize()
    # Importer collects the source layer even after the entities are assigned to review layers.
    # Its DWG material and plot-style handles belong to the source document.
    if cfg["ground_layer"] in doc.layers and cfg["ground_layer"] not in {e.dxf.layer for e in model}:
        doc.layers.remove(cfg["ground_layer"])
    for e in source.modelspace().query('INSERT[layer=="网格"]'):
        for v in e.virtual_entities():
            if v.dxftype()=="LWPOLYLINE":
                tag(model.add_lwpolyline(v.get_points("xy"),close=True,dxfattribs={"layer":"ZW-GRID"}),e.dxf.handle)
    for h,poly in scene["sections"].items():
        tag(model.add_lwpolyline([cad(p) for p in poly],close=True,dxfattribs={"layer":"ZW-SECTIONS"}),h)
    for r in scene["ground"]:
        if "annotation" in r:
            a=r["annotation"]
            tag(text(f"{a['label']}  {a['stated_m2']:g} m²",cad(a["xy"]),950,"ZW-LABEL"),a["note"],r["handle"])
    pts=[cad(p) for zone in scene["sections"].values() for p in zone]
    ox=max(x for x,y in pts)+18000
    oy=max(y for x,y in pts)
    text("点景大乔核对表   规格 cm   数量 株", (ox,oy+8500),3000,"ZW-STOCK")
    cols=[0,15000,53000,79000,106000,132000,167000]
    for i,row in enumerate([["序号","树种","H","P","胸径","分枝点","株数"]]+[
            [str(l[k]) if k in l else "—" for k in ("row","name","height_cm","crown_cm","trunk_cm","branch_cm","count")]
            for l in scene["lots"]]):
        for xx,t in zip(cols,row):
            text(t,(ox+xx,oy-i*6500),2300,"ZW-STOCK")
    text("未列规格依原 CAD 图示直径定位。保留树、点缀灌木分层。", (ox,oy-13*6500),2000,"ZW-STOCK")
    text("总图与图框外参待补。本图用于位置、线形及规格核对。", (ox,oy-14*6500),2000,"ZW-STOCK")
    x=min(x for x,y in pts)
    y=min(y for x,y in pts)
    doc.set_modelspace_vport(height=(oy-y)*1.09,center=((x+ox+150000)/2,(y+oy)/2))
    doc.saveas(file)
    reopened=ezdxf.readfile(file)
    audit=reopened.audit()
    actual=list(reopened.modelspace().query("INSERT"))
    if audit.errors or audit.fixes or len(actual)!=len(scene["plants"]):
        raise ValueError("Planting DXF failed entity readback")
    keyed={b.get_xdata("ZW_SOURCE")[0].value:b for b in actual}
    for p in scene["plants"]:
        b=keyed[p["handle"]]
        if math.dist((b.dxf.insert.x,b.dxf.insert.y),cad(p["xy"]))>.0001 or abs(b.dxf.xscale*cfg["model_to_m"]-p["diameter_m"])>1e-8:
            raise ValueError("Changed position or crown "+p["handle"])
    return Counter(e.dxftype() for e in reopened.modelspace())


def line_study(scene,source,delivery):
    font=lambda size:ImageFont.truetype("msyh.ttc",size)
    report={}
    image=Image.new("RGB",(1500,1060),"#F8F7F2")
    draw=ImageDraw.Draw(image)
    draw.text((38,23),"ZW 施工原线　/　弧势与地被分界",font=font(38),fill="#233F33")
    draw.text((40,89),"按各自边界等比绘制。褐色为所量圆弧，点线为弦；数值单位为米。",font=font(21),fill="#4D6256")
    examples=(("98FCA","护坡草坪　长边缓收",16),("8AAD4","南天竹　主肩与回抱",15),
              ("8B365","杜鹃　带状边缘转折",36),("85B62","复合面　外缘与内孔",34))
    for j,(h,title,ix) in enumerate(examples):
        r=next(row for row in scene["ground"] if row["handle"]==h)
        outline=r["linked_boundaries"][0] if r["linked_boundaries"] else h
        verts=source.entitydb[outline].get_points("xyb")
        x,y,b=verts[ix]
        u,v,_=verts[(ix+1)%len(verts)]
        c=math.hypot(u-x,v-y)/1000
        rise=c*abs(b)/2
        sweep=4*math.atan(b)
        p0=(x/1000,y/1000)
        p1=(u/1000,v/1000)
        radius=c*(1+b*b)/(4*abs(b))
        center=((p0[0]+p1[0])/2-(p1[1]-p0[1])*(1-b*b)/(4*b),
                (p0[1]+p1[1])/2+(p1[0]-p0[0])*(1-b*b)/(4*b))
        angle=math.atan2(p0[1]-center[1],p0[0]-center[0])
        arc=[(center[0]+radius*math.cos(angle+sweep*i/60),center[1]+radius*math.sin(angle+sweep*i/60)) for i in range(61)]
        west,south,east,north=r["bounds"]
        left,top=42+(j%2)*730,152+(j//2)*445
        scale=min(640/(east-west),275/(north-south))
        ox=left+325-(east-west)*scale/2
        oy=top+67+(275-(north-south)*scale)/2
        xy=lambda pt:(ox+(pt[0]-west)*scale,oy+(north-pt[1])*scale)
        draw.line((left,top,left+670,top),fill="#AEB8A9",width=2)
        draw.text((left,top+10),title,font=font(26),fill="#233F33")
        for ring in r["rings"]:
            draw.line([xy(p) for p in ring["points"]],fill="#395B48",width=3,joint="curve")
        a1,a2=xy(p0),xy(p1)
        for t in range(0,20,2):
            draw.line([tuple(a+(bb-a)*i/20 for a,bb in zip(a1,a2)) for i in (t,t+1)],fill="#989C8E",width=2)
        draw.line([xy(p) for p in arc],fill="#A65835",width=5)
        for pt in (a1,a2):
            draw.ellipse((pt[0]-3,pt[1]-3,pt[0]+3,pt[1]+3),fill="#713B25")
        draw.text((left,top+355),f"弦长 {c:.2f}　矢高 {rise:.2f}　转角 {abs(math.degrees(sweep)):.1f}°",font=font(20),fill="#233F33")
        draw.text((left,top+396),f"源面 {h}　边线 {outline}　面积 {r['area_m2']:.2f} m²　内孔 {len(r['rings'])-1}",font=font(16),fill="#526854")
        report[h]=dict(outline=outline,segment=ix,chord_m=c,rise_m=rise,radius_m=radius,
                       sweep_degrees=math.degrees(sweep),area_m2=r["area_m2"],holes=len(r["rings"])-1)
    image.save(delivery/"ZW-原图地被线四例.png")
    return report


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    for arg in ("scene","dxf","work","delivery"):
        ap.add_argument(arg,type=Path)
    a=ap.parse_args()
    scene=read(a.scene)
    if fingerprint(a.dxf)!=scene["dxf_sha256"]:
        raise ValueError("Source DXF changed")
    doc=ezdxf.readfile(a.dxf)
    cad=export_cad(scene,doc,read(DEFAULT),a.delivery/"ZW-四分区种植核对.dxf")
    curves=line_study(scene,doc,a.delivery)
    save(a.work/"CAD与地被弧段核对.json",dict(cad=cad,curves=curves))

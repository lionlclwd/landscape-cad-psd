"""Compare three observed CAD outlines with nine equal-area planting curve exercises."""
import argparse
import json
import math
from pathlib import Path

import ezdxf
import numpy as np
from ezdxf import path as cadpath
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import Polygon

from turtleback import PROFILES, cubic_controls, value


REFS = Path(__file__).resolve().parents[1]/"references"
RISES = (.72,1.,1.35)
AREA = 180.


def plot_points(points, center, zoom):
    xy = points-(points.min(axis=0)+points.max(axis=0))/2
    return [tuple(p) for p in xy*np.array([zoom,-zoom])+center]


def exercise(variant, width, depth):
    curves = cubic_controls(variant)*[width,depth]
    samples = np.vstack([value(c,np.arange(120)[:,None]/120) for c in curves])
    factor = math.sqrt(AREA/Polygon(samples).area)
    return samples*factor, np.asarray(PROFILES[variant])*[width,depth]*factor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    parser.add_argument("--style",default="warm-canopy-court")
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True,parents=True)
    png = args.output/"龟背地被线-原图与九组练习.png"
    dxf = args.output/"龟背地被线-九组可编辑样线.dxf"
    if png.exists() or dxf.exists():
        raise FileExistsError("Choose a fresh exercise output")
    sources = json.loads((REFS/"ankang-ground-arcs.json").read_text("utf8"))["examples"]
    styles = json.loads((REFS/"style-profiles.json").read_text("utf8"))["profiles"]
    style = next(p for p in styles if p["id"]==args.style)
    plant = "#"+style["render_preset"]["planting_hex"]
    base = "#"+style["render_preset"]["site_base_hex"]
    paper = Image.new("RGB",(1680,960),"#F9F8F3")
    draw = ImageDraw.Draw(paper)
    def text(x,y,words,size,bold=False):
        font=ImageFont.truetype("msyhbd.ttc" if bold else "msyh.ttc",size)
        draw.text((x,y),words,font=font,fill="#263932")
    text(50,28,"龟背型地被线  /  原图读线与等面积练习",38,True)
    text(51,93,"左列取自安康运动公园「05 草灌线」。右侧每块均为 180 m²，同一比例观看起拱和收肩。",22)
    xs=[248,664,1053,1440]
    for x,label in zip(xs,["安康原图摘线","浅拱  ×0.72","中拱  ×1.00","饱满拱  ×1.35"]):
        text(x-99,158,label,23,True)
    doc=ezdxf.new("R2013")
    doc.units=ezdxf.units.M
    model=doc.modelspace()
    doc.layers.new("REFERENCE")
    doc.layers.new("EXERCISE")
    doc.layers.new("LABEL")
    expected={}
    for i,(source,width,depth) in enumerate(zip(sources,(33,27,21),(13,15,20))):
        y=285+i*234
        draw.line((50,y-87,1630,y-87),fill="#D3D8D0",width=1)
        verts=np.asarray(source["xyb"])
        offset=(40,102-i*46)
        ref=model.add_lwpolyline([(x+offset[0],v+offset[1],b) for x,v,b in verts],
                                 format="xyb",close=True,dxfattribs={"layer":"REFERENCE"})
        raw=np.array([(p.x,p.y) for p in cadpath.make_path(ref).flattening(.015)])
        angle=np.linalg.eigh(np.cov(raw.T))[1][:,-1]
        orient=np.array([angle,[-angle[1],angle[0]]]).T
        local=raw@orient
        zoom=min(290/max(np.ptp(local,axis=0)[0],1),134/max(np.ptp(local,axis=0)[1],1))
        draw.line(plot_points(local,(xs[0],y),zoom),fill="#56685D",width=3)
        a=source["arc_index"]
        chord=math.dist(verts[a,:2],verts[(a+1)%len(verts),:2])
        sag=chord*abs(verts[a,2])/2
        text(62,y+73,f"{source['name']}   {source['handle']}",22,True)
        text(62,y+109,f"取样弧弦长 {chord:.1f} m，矢高 {sag:.1f} m",17)
        model.add_text(source["handle"],dxfattribs={"layer":"LABEL","height":1.4,
                       "insert":(20,offset[1]-33)})
        for j,rise in enumerate(RISES):
            pts,controls=exercise(source["variant"],width,depth*rise)
            poly=Polygon(pts)
            if not poly.is_valid or abs(poly.area-AREA)>.001:
                raise ValueError("Invalid exercise footprint")
            drawing=plot_points(pts,(xs[j+1],y),8.8)
            draw.polygon(drawing,fill=base)
            draw.line([*drawing,drawing[0]],fill=plant,width=3,joint="curve")
            w,h=np.ptp(pts,axis=0)
            text(xs[j+1]-104,y+86,f"{w:.1f} × {h:.1f} m",19)
            at=np.array([92+j*45,94-i*46])
            spline=model.add_spline(dxfattribs={"layer":"EXERCISE"})
            spline.set_closed([(x,y,0) for x,y in controls+at])
            expected[spline.dxf.handle]=Polygon(pts+at)
            model.add_text(f"{source['variant']}  x{rise:.2f}",dxfattribs={"layer":"LABEL","height":1.3,
                           "insert":(at[0]-16,at[1]-16)})
    text(50,910,f"彩平用色取自「{style['name']}」。DXF 中每个练习轮廓均为一条可编辑的三次闭合样条。",18)
    doc.set_modelspace_vport(height=159,center=(100,44))
    doc.saveas(dxf)
    saved=ezdxf.readfile(dxf)
    audit=saved.audit()
    if audit.errors or audit.fixes:
        raise ValueError("DXF audit found structural errors or required repairs")
    for handle,shape in expected.items():
        spline=saved.entitydb[handle]
        tool=spline.construction_tool()
        knots=tool.knots()
        ts=np.linspace(knots[tool.degree],knots[-tool.degree-1],1601)
        actual=Polygon([(p.x,p.y) for p in tool.points(ts)])
        if not spline.closed or not actual.is_valid or actual.hausdorff_distance(shape)>.003 or abs(actual.area-AREA)>.012:
            raise ValueError("Reopened CAD spline differs from the plotted exercise: "+handle)
    paper.save(png)
    print(f"{png} · {len(expected)} editable M-unit splines verified")


if __name__=="__main__":
    main()

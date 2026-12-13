"""Compare six planting recipes on the same registered group and include their editable CAD alternatives."""
import argparse
import copy
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import ezdxf
from ezdxf import path as cad_path
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import Polygon

from concept_planting_board import case_strata
from offline_grading import REFS, parser, read_json, run, save_json
from style_asset_cases import BUNDLE, INDEX, select_case


NOTES=[
    ("树冠下留透景，浅色团块压低前缘。","深色球与剑形叶丛在中段交替。"),
    ("蓝花沿步道间断重现，芙蓉菊收边。","龟甲冬青球与宽叶牡丹错开。"),
    ("三道直线色篱在转角收头。","角部用两簇鼠尾草呼应，前缘降低。"),
    ("匍匐迷迭香铺成大面，花丛间隔出现。","实际落位按坐凳、踏步和通行边界裁切。"),
    ("龙柏与龙舌兰立起，薰衣草贴地展开。","实际种植岛之间保留砾石与汀步。"),
    ("罗汉松塔、蓝冰柏沿路错落重复。","球形接在中层，低花团接到路边。"),
]


def draw_cad_details(cad, scenes, output):
    sheet = Image.new("RGB", (2820, 1040), "white")
    pen = ImageDraw.Draw(sheet)
    scale = 3.04
    for i, key in enumerate(scenes):
        doc = ezdxf.readfile(cad / (key + ".dxf"))
        detail = doc.layouts.get("G1-PLANT")
        x, y = 18 + (i % 3)*940, 24 + (i // 3)*514

        def xy(point):
            return (x + point[0]*scale, y + 42 + (162-point[1])*scale)

        def render(entity, is_dimension=False):
            kind = entity.dxftype()
            layer = entity.dxf.layer
            if kind == "DIMENSION":
                for primitive in entity.virtual_entities():
                    render(primitive, True)
            elif kind == "SPLINE":
                vertices = cad_path.make_path(entity).flattening(.08)
                pen.line([xy(v) for v in vertices], fill="#222222", width=2)
            elif kind == "LINE":
                pen.line((xy(entity.dxf.start), xy(entity.dxf.end)), fill="#616161", width=1)
            elif kind == "CIRCLE":
                px, py = xy(entity.dxf.center)
                r = entity.dxf.radius * scale
                pen.ellipse((px-r,py-r,px+r,py+r), outline="#333333")
            elif kind == "TEXT" and layer == "BED-NOTE" and entity.dxf.insert.y <= 160:
                align, anchor, _ = entity.get_placement()
                font = ImageFont.truetype("simsun.ttc", round(entity.dxf.height*scale*1.6))
                pen.text(xy(anchor), entity.dxf.text, fill="#222222", font=font,
                         anchor="rs" if align.name == "RIGHT" else "ls")
            elif kind == "MTEXT" and is_dimension:
                font = ImageFont.truetype("simsun.ttc", 11)
                pen.text(xy(entity.dxf.insert), entity.plain_text(), fill="#454545", font=font, anchor="ms")

        font = ImageFont.truetype("msyhbd.ttc", 24)
        pen.text((x+32, y), scenes[key]["title"], fill="#222222", font=font)
        for entity in detail:
            if entity.dxf.layer not in {"BED-CLOUD", "BED-PATTERN", "VIEWPORT"}:
                render(entity)
    sheet.save(output, optimize=True)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("boundary",type=Path)
    ap.add_argument("output",type=Path)
    a=ap.parse_args()
    dest=a.output.resolve()
    dest.mkdir(exist_ok=True,parents=True)
    cfg=read_json(REFS/"zw-grading-options.json")
    scenes=read_json(REFS/"flower-border-scenes.json")["scenes"]
    base=cfg["options"][0]
    cfg["options"]=[]
    for key,scene in scenes.items():
        pf=copy.deepcopy(base)
        pf.update(id=key,title=scene["title"],
                  ground_by_bed={f"G{i+1}":key for i in range(len(pf["beds"]))})
        cfg["options"].append(pf)
    cad=dest/"六种花境CAD"
    with TemporaryDirectory() as tmp:
        recipe=Path(tmp)/"studies.json"
        save_json(recipe,cfg)
        run(parser().parse_args([str(a.boundary),str(cad),"--options",str(recipe),"--workers","4"]))
    case=select_case("woodland-pond",200)
    tile=Image.open(BUNDLE/read_json(INDEX)["tiles"][case["roles"]["SHRUB"]["tile"]]["file"]).convert("RGB")
    tones=["#"+v for v in case_strata(tile)]
    sheet=Image.new("RGB",(2100,1575),"#FBFAF6")
    pen=ImageDraw.Draw(sheet)
    def text(x,y,s,size,bold=False,fill="#253D32"):
        pen.text((x,y),s,font=ImageFont.truetype("msyhbd.ttc" if bold else "msyh.ttc",size),fill=fill)
    text(63,40,"六种花境的中层与地被",58,True)
    text(66,132,"ZW 同一场界的 G1 组团　 /　品种共边与中层冠幅　 /　图2-2 林下青潭原板色",28)
    pen.line((64,197,2036,197),fill="#9DA696",width=2)
    for i,(key,scene) in enumerate(scenes.items()):
        result=read_json(cad/(key+".json"))
        bed=result["beds"][0]
        shape=Polygon(bed["rings"][0])
        x=64+(i%3)*668
        y=225+(i//3)*632
        text(x,y,scene["title"],32,True)
        c=np.asarray(shape.centroid.coords[0])
        points=np.asarray(shape.minimum_rotated_rectangle.exterior.coords)
        sides=np.diff(points,axis=0)
        axis=sides[np.linalg.norm(sides,axis=1).argmax()]
        axis/=np.linalg.norm(axis)
        if axis[1]<0: axis*=-1
        matrix=np.column_stack([axis,[axis[1],-axis[0]]])
        local=(np.asarray(shape.exterior.coords)-c)@matrix
        lower,upper=local.min(axis=0),local.max(axis=0)
        zoom=min(615/(upper[0]-lower[0]),248/(upper[1]-lower[1]))
        def xy(p):
            return ((np.asarray(p)-c)@matrix-(lower+upper)/2)*zoom+[x+310,y+204]
        zones=[z for z in result["zones"] if z["bed"]==bed["id"]]
        for z in zones:
            mask=Image.new("1",(650,325))
            brush=ImageDraw.Draw(mask)
            for j,r in enumerate(z["rings"]):
                brush.polygon([tuple(p) for p in xy(r)-[x,y+40]],fill=int(j==0))
            sheet.paste(tones[min(2,z["tier"]-1)],(x,y+40,x+650,y+365),mask)
        for z in zones:
            for r in z["rings"]:
                pen.line([tuple(p) for p in xy(r)],fill="#F8F8ED",width=2)
        for t in [m for m in result["middle"] if m["bed"]==bed["id"]]:
            px,py=xy(t["xy"])
            r=t["crown_m"]*zoom/2
            box=(px-r,py-r,px+r,py+r)
            if t.get("habit")=="rosette":
                theta=np.arange(24)*math.tau/24
                radius=np.where(np.arange(24)%2==0,r,.34*r)
                pen.polygon(list(zip(px+radius*np.cos(theta),py+radius*np.sin(theta))),fill=tones[2],outline="#526547")
            else:
                pen.ellipse(box,fill=tones[1],outline="#526547",width=2)
                if t["form"]=="ball":
                    pen.arc((px-r*.75,py-r*.75,px+r*.75,py+r*.75),185,293,fill="#F4F2E4",width=2)
                elif t.get("habit")=="columnar":
                    pen.line([(px-r*.56,py),(px+r*.56,py)],fill="#526547",width=2)
                    pen.line([(px,py-r*.56),(px,py+r*.56)],fill="#526547",width=2)
        text(x,y+357,NOTES[i][0],24)
        text(x,y+405,NOTES[i][1],23)
        species=list(dict.fromkeys(z["species"] for z in zones))
        text(x,y+482,"、".join(species[:3]),19,fill="#51614F")
        if len(species)>3:text(x,y+524,"、".join(species[3:]),19,fill="#51614F")
    pen.line((64,1490,2036,1490),fill="#9DA696",width=2)
    text(65,1511,"分块表示植物占地，冠圈表示中层独立植株。图中集中展示林下层，完整 CAD 同时保留上层乔木。",22)
    sheet.save(dest/"六种花境配植对照.png",optimize=True)
    draw_cad_details(cad, scenes, dest/"六种花境白底线稿.png")


if __name__=="__main__":
    main()

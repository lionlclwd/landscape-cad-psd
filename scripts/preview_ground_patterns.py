"""Draw the nine-panel key from actual print-board proposals, using each style's own swatches."""
import argparse
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import box

from ground_patterns import CATALOG
from planting_design import design_planting, resolve_settings
from turtleback import flatten_knots


def draw_key(output):
    width, height = 30, 12
    outline = list(box(0,0,width,height).exterior.coords)[:-1]
    geom = dict(site=[dict(name="SITE",loops=[outline])],fields=[dict(name="BED",loops=[outline])],
                paving=[dict(name="WALK",loops=[list(box(0,-2,width,-1).exterior.coords)])])
    styles = defaultdict(list)
    for key,number in CATALOG["styles"].items():
        styles[number].append(key)
    canvas = Image.new("RGB",(2250,1530),"#FAF9F5")
    pen = ImageDraw.Draw(canvas)
    def write(x,y,text,size,bold=False,color="#20392F"):
        font = ImageFont.truetype("msyhbd.ttc" if bold else "msyh.ttc",size)
        pen.text((x,y),text,font=font,fill=color)
    write(64,34,"九种地被的边界与分块",60,True)
    write(68,127,"同一块 30 × 12 m 种植地　 /　麦冬与苔草　 /　白色区域为可保留的开敞地",29)
    pen.line((64,190,2185,190),fill="#9FAA9C",width=2)
    for number in range(1,10):
        names=[]
        for style in styles[number]:
            settings=resolve_settings(dict(tree_count=0,ground_cover=.66,beds=["BED"]),style,scale=200)
            plan=design_planting(geom,[],[0,0,width,height],1,settings)
            names.append(settings["style_palette"]["name"])
            if style!=styles[number][0]:
                continue
            x=66+((number-1)%3)*721
            y=213+((number-1)//3)*422
            write(x,y,f"{'一二三四五六七八九'[number-1]}　{CATALOG['forms'][str(number)]}",38,True)
            left,top=x,y+76
            zoom=21.8
            area=Image.new("RGB",(round(width*zoom)+1,round(height*zoom)+1),"#FFFFFF")
            draw_area=ImageDraw.Draw(area)
            seam_rings=[]
            for row in plan["ground"]:
                mask=Image.new("1",area.size)
                m=ImageDraw.Draw(mask)
                loops=([flatten_knots(k,.002) for k in row["bezier_loops"]]
                       if "bezier_loops" in row else row["loops"])
                for i,r in enumerate(loops):
                    points=[tuple(p) for p in np.asarray(r)*[zoom,-zoom]+[0,height*zoom]]
                    m.polygon(points,fill=int(i==0))
                    seam_rings.append(points+[points[0]])
                area.paste("#"+row["color"],mask=mask)
            for ring in seam_rings:
                draw_area.line(ring,fill="#314135",width=2)
            canvas.paste(area,(left,top))
            pen.rectangle((left,top,left+area.width,top+area.height),outline="#AEB8AA",width=2)
        write(x,y+356," / ".join(names),24,color="#495E50")
    output.parent.mkdir(exist_ok=True,parents=True)
    canvas.save(output,optimize=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    draw_key(parser.parse_args().output)

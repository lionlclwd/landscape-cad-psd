"""Export a registered planting schedule and review plates from a verified reference-PSD plan."""
import argparse
import csv
import json
import math
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps
from psd_tools import PSDImage

from board_patch import load_font
from trained_plan_assets import file_hash


PAPER = '#F8F8F3'
INK = '#294239'
TIER = {'high':'高层', 'mid':'中层', 'low':'低层'}


def read(path):
    return json.loads(path.read_text('utf8'))


def write_schedule(path, reg, plan):
    matrix = reg['cad_to_sheet']
    grades = {(v['species'],v['stock_grade']):v for v in plan['stock_lots']}
    with path.open('w',encoding='utf-8-sig',newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['图上编号','配置类别','建议树种或地被','分区','层次','株数','面积 m²','冠径 m',
                         '苗高 m','CAD X m','CAD Y m','图示或规格依据','意向 PSD 图层'])
        for t in reg['trees']+reg['planting_design']['trees']:
            x,y = t['center']
            grade = grades.get((t['species'],t.get('stock_grade')))
            meta = reg['library']['crowns'][t['asset_id']]
            writer.writerow([t['handle'],'新增' if grade else 'CAD 原位',t['species'],t.get('bed') or t['design_zone'],
                TIER[t['tier']] if grade else '',1,'',round(2*t['r']/matrix[0][0],3),t.get('height_m',''),
                round((x-matrix[0][2])/matrix[0][0],3),round((y-matrix[1][2])/matrix[1][1],3),
                grade['stock_label']+' / '+grade['source'] if grade else t.get('species_basis','冠径取原 CAD 圆，树种为方案建议'),
                meta['layer_name']+(' + 树-白' if meta.get('branch_id') else '')])
        for bed in plan['ground']:
            writer.writerow([bed['name'].split()[0],'地被',bed['species'],bed['bed'],'地被','',
                             round(bed['area_m2'],2),'','','','','可编辑种植边界','绿地肌理'])


def planting_map(board, path, frame, retained, added):
    trees = retained+added
    species = list(dict.fromkeys(t['species'] for t in added+retained))
    colors = ['#276749','#B0831F','#007C86','#A8593D','#515A91','#963F65','#70578B']
    palette = {name:colors[i%len(colors)] for i,name in enumerate(species)}
    width = 1880
    scale = width/(frame[2]-frame[0])
    height = round((frame[3]-frame[1])*scale)
    margin,top = 45,102
    background = ImageOps.grayscale(board.crop(frame)).convert('RGB').resize((width,height),Image.Resampling.LANCZOS)
    background = Image.blend(background,Image.new('RGB',background.size,PAPER),.49)
    result = Image.new('RGB',(width+2*margin,height+top+130),PAPER)
    result.paste(background,(margin,top))
    pen = ImageDraw.Draw(result)
    pen.text((margin,18),'新城管委会临时绿地　树种配置索引',font=load_font(37),fill=INK)
    pen.text((margin,66),f'圆点为 {len(retained)} 株原位配置，菱形为 {len(added)} 株增植。',font=load_font(20),fill=INK)
    for group,diamond in ((retained,False),(added,True)):
        for t in group:
            cx,cy = t['center']
            x,y = margin+(cx-frame[0])*scale,top+(cy-frame[1])*scale
            color = palette[t['species']]
            if diamond:
                pen.polygon([(x,y-8),(x+8,y),(x,y+8),(x-8,y)],fill=color,outline='white',width=2)
            else:
                pen.ellipse((x-5,y-5,x+5,y+5),fill=color,outline='white',width=1)
    counts = Counter(t['species'] for t in trees)
    for i,name in enumerate(species):
        x,y = margin+i*width/len(species),top+height+29
        pen.ellipse((x,y+5,x+18,y+23),fill=palette[name])
        pen.text((x+27,y),f'{name}　{counts[name]} 株',font=load_font(22),fill=INK)
    pen.text((margin,top+height+80),'苗木编号、坐标、冠径及增植规格见配植清单。',font=load_font(19),fill='#52685A')
    result.save(path)


def window(image,center,diameter):
    x,y = center
    return image.resize((224,184),Image.Resampling.LANCZOS,
                        (x-.87*diameter,y-.715*diameter,x+.87*diameter,y+.715*diameter))


def crown_comparison(board, path, reg, previous=None):
    trees = reg['trees']+reg['planting_design']['trees']
    motifs = reg['library']['crowns']
    original = PSDImage.open(next(iter(motifs.values()))['source']).topil().convert('RGB')
    keys = sorted({t['asset_id'] for t in trees},key=lambda k:(motifs[k].get('branch_id') is not None,motifs[k]['layer_id']))
    labels = ['意向原板','替换前','配植成稿'] if previous else ['意向原板','配植成稿']
    result = Image.new('RGB',(146+232*len(keys),108+192*len(labels)+26),PAPER)
    pen = ImageDraw.Draw(result)
    pen.text((18,14),'意向 PSD 原树与新城配植',font=load_font(30),fill=INK)
    for i,label in enumerate(labels):
        pen.text((15,108+i*192+72),label,font=load_font(20),fill=INK)
    for i,key in enumerate(keys):
        meta = motifs[key]
        def clearance(t):
            return min(1.5,min(math.dist(t['center'],u['center'])-u['r'] for u in trees if u is not t)/t['diameter'])+.003*t['diameter']
        t = max((t for t in trees if t['asset_id']==key),key=clearance)
        x = 138+232*i
        pen.text((x,63),meta['layer_name']+(' ＋ 树-白' if meta.get('branch_id') else ''),font=load_font(20),fill=INK)
        a,b,c,d = meta['bbox_px']
        views = [window(original,((a+c)/2,(b+d)/2),max(c-a,d-b))]
        if previous:
            views.append(window(previous,t['center'],t['diameter']))
        views.append(window(board,t['center'],t['diameter']))
        for j,im in enumerate(views):
            result.paste(im,(x,108+j*192))
    result.save(path,quality=96,subsampling=0)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('work',type=Path)
    parser.add_argument('--previous',type=Path,help='Verified earlier work directory on the same CAD sheet')
    args=parser.parse_args()
    job=read(args.work/'print-job.json')
    reg=read(args.work/'registration.json')
    plan=read(args.work/'planting-plan.json')
    audit=read(args.work/'audit.json')
    if not audit.get('original_psd_trees') or file_hash(job['output'])!=audit['sha256']:
        raise ValueError('Expected a verified reference-PSD planting delivery')
    dest=Path(job['output']).parent
    previous=None
    if args.previous:
        earlier=read(args.previous/'registration.json')
        if any(earlier[k]!=reg[k] for k in ('source_dxf_sha256','cad_to_sheet')):
            raise ValueError('The previous plan has a different CAD registration')
        with Image.open(read(args.previous/'print-job.json')['preview']) as image:
            previous=image.convert('RGB')
    write_schedule(dest/'配植清单.csv',reg,plan)
    with Image.open(job['preview']) as saved:
        board=saved.convert('RGB')
    planting_map(board,dest/'树种配置索引.png',job['linework_proof']['frame'],reg['trees'],reg['planting_design']['trees'])
    crown_comparison(board,dest/'原板与成稿树冠对照.jpg',reg,previous)
    board.thumbnail((1550,1100),Image.Resampling.LANCZOS)
    board.save(dest/'整图预览.jpg',quality=94,subsampling=0)


if __name__=='__main__':
    main()

"""Build the offline board picker using the production preset, material and north symbol code."""
import argparse
import base64
import io
import json
from pathlib import Path

from PIL import Image
from psd_tools import PSDImage

from export_north_arrows import svg
from export_surface_finishes import BRIEF, sample_library, sample_pair
from north_arrow import PRESETS, build_symbol, symbol_colors
from prepare_print_board import apply_style_recipe, named_recipe, read
from style_asset_cases import INDEX, RULES, SKILL, load, select_case
from surface_profiles import finish_info


def thumbnail(image, size, lossless=False):
    picture=image.copy()
    picture.thumbnail(size,Image.Resampling.LANCZOS)
    stream=io.BytesIO()
    picture.save(stream,format='WEBP',quality=93,lossless=lossless)
    return 'data:image/webp;base64,'+base64.b64encode(stream.getvalue()).decode()


def build(night=None):
    brief=read(BRIEF)
    library=sample_library()
    park=read(RULES.with_name('modern-park-preset.json'))
    plants=SKILL.parent/'分析成果/植物素材'
    native={record['id']:record for record in load(plants/'assets.json')['assets']}
    entries={}
    for profile in read(RULES.with_name('style-profiles.json'))['profiles']:
        key=profile['id']
        selection=select_case(key,None)
        recipe=named_recipe(None,key)
        variants={}
        for scale in (150,450,750,1500):
            cfg,summary=apply_style_recipe(dict(brief,scale=scale),recipe)
            colors=symbol_colors(cfg['solid'],cfg['paint'])
            patch=sample_pair(cfg,summary,library,(480,202))
            variants[scale]=thumbnail(patch,patch.size,True)
        rows=[]
        if selection['sheet']:
            record=load(INDEX)['cases'][selection['id']]
            column=profile['source_column']
            left,right=(0,1580,3250,4961)[column-1:column+1]
            with Image.open(SKILL.parent/record['preview']) as original:
                plan=thumbnail(original.crop((left+50,2370,right-57,3425)),(1120,750))
                for role,meta in record['roles'].items():
                    rows.append([role,'图层 '+', '.join('/'.join(map(str,path)) for path in meta['source_layers']),
                                 thumbnail(original.crop(meta['sample_bbox']),(390,142))])
            source=f"图 {profile['source_board']}  /  CASE {selection['case'].upper()}  ·  SCALE {selection['sheet']}"
            if profile['lawn_role']=='SHRUB':
                source+='  ·  无 LAWN，草地沿用同列 SHRUB'
        elif key=='cloudwater-park':
            plan=thumbnail(PSDImage.open(SKILL.parent/park['source']).topil(),(1250,780))
            source='独立 PSD  /  1174578184  ·  7200 × 4154 px'
            for asset,meta in {**park['plants'],**park['materials']}.items():
                with Image.open(SKILL.parent/park['directory']/meta['file']) as image:
                    rows.append([meta.get('layer_name','绿地肌理-中'),asset+'  ·  ID '+str(meta['layer_id']),
                                 thumbnail(image,(300,152))])
        else:
            source='夜景原库  /  深蓝底 · 暖金灯光'
            plan=thumbnail(Image.open(night),(1120,750)) if night else variants[750]
            for asset in selection['allowed']:
                with Image.open(plants/native[asset]['file']) as image:
                    rows.append(['夜景树冠',asset,thumbnail(image,(240,152))])
        entries[key]=dict(name=profile['name'],description=profile['visual_direction'],source=source,
                          sourceId=selection['id'],plan=plan,rows=rows,patch=variants,
                          colors=cfg['surface_finish']['targets'],finish=finish_info(key),north=PRESETS[key],
                          svg=svg(build_symbol(key,colors,(120,120),240,0)),paper=colors['paper'])
    output=SKILL/'references/style-asset-guide.html'
    output.write_text(PAGE.replace('__DATA__',json.dumps(entries,ensure_ascii=False,separators=(',',':'))),'utf8')
    print(output,len(entries),output.stat().st_size)


PAGE='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>景观彩平 / 13 套原板预设</title><style>
*{box-sizing:border-box}body{background:#f3f3ec;color:#213d35;margin:0;font:16px/1.55 'Microsoft YaHei',sans-serif}main{max-width:1480px;margin:auto;padding:36px 4vw}h1{font:600 clamp(28px,4vw,44px) 'Noto Serif SC',serif;margin:6px 0 22px}h2{margin:0 0 7px;font-size:23px}small,p{color:#52695f}small{display:block;letter-spacing:.03em}p{margin:6px 0 14px}header{border-bottom:2px solid;padding-bottom:17px;margin-bottom:20px}input,button,select{font:inherit;color:inherit;border:1px solid #acb7ae;background:white;padding:7px;border-radius:4px}input{width:95px}button{cursor:pointer}a{color:#285747}nav,header,.controls,.compass{display:flex;gap:18px;flex-wrap:wrap;align-items:center}header{justify-content:space-between}nav{margin:24px 0;gap:9px}nav button{flex:1 0 154px;max-width:240px;font-size:14px;text-align:left;background:white;padding:6px 6px 10px;white-space:nowrap}nav img{display:block;width:100%;height:88px;object-fit:cover;margin-bottom:6px}nav button[aria-pressed=true]{background:#204739;color:white;border-color:#204739}section{display:grid;grid-template-columns:1.45fr 1fr;gap:21px}article,figure{margin:0;background:white;padding:20px}figure img{width:100%;max-height:480px;object-fit:contain}figcaption{margin:10px 0 0;color:#586c61;font-size:14px}#patch{width:100%;max-height:206px;object-fit:cover}#arrow{width:106px;height:106px}.compass{border-top:1px solid #dae0da;margin-top:18px;padding-top:10px;font-size:14px}.compass a{display:block;padding-top:8px}.samples{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}.samples img{width:100%;height:100px;object-fit:contain;display:block;margin-bottom:9px}.samples figure{padding:14px}#cloudwater-park .samples img{background:#d9dfd5}.samples small{font-size:12px}code{background:#e8eee6;display:inline-block;padding:5px 10px;margin-bottom:10px}#assetTitle{margin-top:30px}@media(max-width:900px){section{grid-template-columns:1fr}nav button{flex:1 0 142px}article,figure{padding:14px}}@media(max-width:500px){header{gap:4px}.samples{grid-template-columns:repeat(2,minmax(0,1fr))}nav button{font-size:12px;min-width:0}.samples figure{overflow-wrap:anywhere}}
</style><main><header><div><small>LANDSCAPE  /  SOURCE ATLAS　　01 — 13</small><h1>景观彩平 · 原板预设</h1><small>四图十一列　/　原夜景　/　现代公园独立 PSD</small></div><div class="controls"><select aria-label="选择风格" id="style"></select><select aria-label="打印比例" id="scale"><option value="150">1 : 150</option><option value="450">1 : 450</option><option value="750" selected>1 : 750</option><option value="1500">1 : 1500</option></select></div></header>
<section><figure><img id="plan" alt="原板配套总图"><figcaption id="origin"></figcaption></figure><article><h2 id="title"></h2><code id="command"></code><small id="source"></small><p id="intro"></p><img id="patch" alt="同套草坪与水面底材校样"><small id="tones"></small><div class="compass"><img id="arrow" alt="同套指北针"><div><b id="needle"></b><br><label>顺时针 ° <input id="angle" type="number" required value="0" step="any"></label><a id="download">下载 SVG · 16 mm</a></div></div><small>指北针角度仅供校样，正式北向需有 CAD 依据。</small></article></section>
<nav id="list" aria-label="预设缩略图"></nav><h2 id="assetTitle"></h2><div id="samples" class="samples"></div></main>
<script id="catalog" type="application/json">__DATA__</script><script>
const get=id=>document.getElementById(id),data=JSON.parse(get('catalog').textContent),style=get('style'),scale=get('scale'),angle=get('angle');
function node(name,text){const element=document.createElement(name);if(text)element.textContent=text;return element}
function image(src,title){const art=node('img');art.alt=title;art.src=src;return art}
for(const [key,item] of Object.entries(data)){
 style.add(new Option(item.name,key));const button=node('button');button.dataset.key=key;button.append(image(item.plan,item.name),item.name);button.onclick=()=>{style.value=key;show();window.scrollTo(0,0)};get('list').append(button)
}
function symbol(){const entry=data[style.value],preview=get('arrow'),link=get('download');preview.hidden=!angle.validity.valid;link.hidden=preview.hidden;if(preview.hidden){link.removeAttribute('href');return}
 const rotation=Number((angle.valueAsNumber%360+360).toFixed(8))%360;const vector=new DOMParser().parseFromString(entry.svg,'image/svg+xml').documentElement;
 vector.querySelectorAll('path').forEach(path=>{const pivot=path.getAttribute('data-pivot');path.setAttribute('transform',`rotate(${rotation} 120 120)`+(pivot?` rotate(${-rotation} ${pivot})`:''))});
 preview.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(new XMLSerializer().serializeToString(vector));preview.style.background='#'+entry.paper;link.href=preview.src;link.download=`${entry.name}-${entry.north}-${rotation}度.svg`}
function show(){const key=style.value,entry=data[key];document.body.id=key;get('title').textContent=entry.name;get('plan').src=entry.plan;get('source').textContent=entry.source;get('intro').textContent=entry.description;get('origin').textContent=key==='luminous-nightscape'?'夜景样图 · 非工程底图':'原图对照 · 选中后锁定本套素材，不随比例换列';get('command').textContent='--style '+key;get('patch').src=entry.patch[scale.value];get('tones').textContent=entry.finish.lawn+' #'+entry.colors.lawn+'　/　'+entry.finish.water+' #'+entry.colors.water;get('needle').textContent=entry.north;symbol();
 get('assetTitle').textContent='本套原始图层与素材　/　'+entry.rows.length;get('samples').replaceChildren();for(const [role,meta,src] of entry.rows){const card=node('figure');card.append(image(src,role),node('strong',role),node('small',meta));get('samples').append(card)}
 document.querySelectorAll('nav button').forEach(button=>button.setAttribute('aria-pressed',button.dataset.key===key));history.replaceState(null,'','#'+key)}
style.value=Object.hasOwn(data,location.hash.slice(1))?location.hash.slice(1):'cloudwater-park';style.onchange=show;scale.onchange=show;angle.oninput=symbol;show();
</script></html>'''


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--night',type=Path)
    build(parser.parse_args().night)

"""Index a bounded batch of public mooool cases, credits and drawing references; never bulk-copy images."""
import argparse
from datetime import date
import hashlib
import html
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlparse
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup
from _io_utils import clean_text, configure_utf8_stdio, iri_to_uri

BASE="https://mooool.com"
SEEDS=[
    ("彩平", "/?s="+quote("彩平")),
    ("总平面图", "/?s="+quote("总平面图")),
    ("新中式园林", "/?s="+quote("新中式")),
    ("传统庭院", "/?s="+quote("庭院")),
    ("山地地形", "/?s="+quote("山地")),
    ("滨水公园", "/?s="+quote("滨水")),
    ("湿地", "/?s="+quote("湿地")),
    ("公园", "/space/park"),
    ("居住", "/space/apartments"),
    ("商业", "/space/commercial"),
    ("更新", "/space/urban-renewal"),
    ("酒店", "/space/hotel"),
    ("儿童", "/space/child-friendly"),
    ("构筑物", "/space/structure"),
    ("廊架", "/?s="+quote("廊架")),
    ("异形廊架", "/?s="+quote("异形")),
    ("手绘总平", "/?s="+quote("手绘 总平")),
    ("拼贴平面", "/?s="+quote("拼贴 平面")),
    ("夜景总平", "/?s="+quote("夜景 总平")),
    ("口袋公园", "/?s="+quote("口袋公园")),
    ("水彩手绘", "/?s="+quote("水彩 平面")),
    ("手绘彩平", "/?s="+quote("手绘 彩平")),
    ("拼贴插画", "/?s="+quote("拼贴 插画")),
    ("夜景灯光", "/?s="+quote("灯光 平面")),
    ("小清新", "/?s="+quote("小清新 公园")),
    ("极简彩平", "/?s="+quote("极简 总平")),
]
TOPICS={"景观构架/廊架":r"廊架|连廊|亭|构筑|pergola|pavilion|canopy", "异形构架候选":r"异形|曲面|双曲|飘带|折板|折线|扭转|起伏|蜿蜒",
        "植物配置":r"乔木|灌木|地被|草本|群落|树阵|林下", "铺装材质":r"铺装|石材|透水|花岗岩|水磨石|木平台|混凝土",
        "水景/海绵":r"雨水|海绵|湿地|滨水|水景|驳岸", "空间组织":r"动线|轴线|轴测|路网|围合|游线|院落",
        "停车与无障碍":r"停车|无障碍|坡道", "儿童活动":r"儿童|游乐|游戏"}
DRAWING_PATTERN=re.compile(r"总平|平面图|彩平|总图|剖面|轴测|结构图|灯光平面|\b(?:plan|plans|master\s*plan|section|sections|axonometric|axonometry)\b",re.I)
DRAWING_URL_PATTERN=re.compile(r"总平|彩平|平面图|masterplan|site[-_]?plan",re.I)
NON_CONTENT_IMG_RE=re.compile(r"wp-content/plugins/|loading\.gif|avatar|emoji|icon|logo|qrcode|wechat",re.I)
UPWARD_CAPTION_RE=re.compile(r"^[△▲↑]|上图|如上图")
DOWNWARD_CAPTION_RE=re.compile(r"^[▽▼↓]|下图|如下图")


def _valid_content_img(im, content):
    if im is None or (content is not None and content not in im.parents and im is not content):
        return None
    src=im.get("data-src") or im.get("data-original") or im.get("src") or ""
    if not src or NON_CONTENT_IMG_RE.search(src):
        return None
    for attr, floor in (("width", 300), ("height", 200)):
        raw=im.get(attr)
        if raw and str(raw).isdigit() and int(raw) < floor:
            return None
    return im, src


def resolve_caption_image(node, content, caption):
    """Resolve the image associated with a drawing caption, honoring figure containers and arrow direction."""
    fig=node.find_parent("figure")
    if fig is not None and (content is None or content in fig.parents or fig is content):
        for im in fig.select("img"):
            found=_valid_content_img(im, content)
            if found:
                return found
    for im in node.select("img"):
        found=_valid_content_img(im, content)
        if found:
            return found
    search_order=("prev", "next") if UPWARD_CAPTION_RE.search(caption) and not DOWNWARD_CAPTION_RE.search(caption) else ("next", "prev")
    for direction in search_order:
        cursor=node
        for _ in range(3):
            im=cursor.find_previous("img") if direction=="prev" else cursor.find_next("img")
            if im is None:
                break
            found=_valid_content_img(im, content)
            if found:
                return found
            cursor=im
    return None

def extract_article_credits(soup, content):
    """Extract categories and credited designers only from the article header/body, never related-post cards."""
    tags=[]
    credits={}
    containers=[el for el in (soup.select_one("header.s-post-header"), content) if el is not None]
    for container in containers:
        for link in container.select("a[href]"):
            href=urljoin(BASE,link["href"])
            label=clean_text(link.get_text(" ",strip=True))
            if not label:
                continue
            if "/space/" in href:
                tags.append(label)
            if "/designer/" in href and href not in credits:
                credits[href]={"name":label,"url":href}
    return list(dict.fromkeys(tags)), list(credits.values())


def drawing_caption(text):
    text=clean_text(text)
    return 0<len(text)<=160 and bool(DRAWING_PATTERN.search(text))


def fetch(url):
    with urlopen(Request(iri_to_uri(url),headers={"User-Agent":"LandscapeCaseStudy/1.0 (public design case reference)"}),timeout=25) as r:
        return r.read()


def main():
    configure_utf8_stdio()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--per-category",type=int,default=4)
    p.add_argument("--max-cases",type=int,default=48)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True);(a.output/"cases").mkdir(exist_ok=True)
    today=date.today().isoformat()
    robot_text=fetch(BASE+"/robots.txt").decode();robots=RobotFileParser();robots.parse(robot_text.splitlines())
    candidates={};failures=[]
    for category,route in SEEDS:
        url=BASE+route
        if not robots.can_fetch("LandscapeCaseStudy",url):
            failures.append({"url":url,"reason":"robots disallow"});continue
        try:
            soup=BeautifulSoup(fetch(url),"html.parser")
            accepted=0
            for anchor in soup.select("h2 a[href],h3 a[href]"):
                link=urljoin(BASE,anchor["href"]);title=clean_text(anchor.get_text(" ",strip=True))
                if urlparse(link).netloc!="mooool.com" or not urlparse(link).path.endswith(".html") or not title:continue
                if any(t in title for t in ["合集","招聘","招募","EzAI"]):continue
                row=candidates.setdefault(link,{"url":link,"title":title,"discovered_in":[]})
                if category not in row["discovered_in"]:row["discovered_in"].append(category)
                accepted+=1
                if accepted>=a.per_category:break
            print(json.dumps({"category":category,"selected":accepted},ensure_ascii=False),flush=True)
        except Exception as e:
            failures.append({"url":url,"reason":type(e).__name__+": "+str(e)[:120]})
        time.sleep(0.35)
    records=[]
    for row in list(candidates.values())[:a.max_cases]:
        ident="MOO-"+hashlib.sha256(row["url"].encode()).hexdigest()[:12]
        cached=a.output/"cases"/(ident+".json")
        if cached.exists():
            item=json.loads(cached.read_text(encoding="utf-8"));item["discovered_in"]=row["discovered_in"]
            item["title"]=clean_text(item.get("title",""))
            item["drawing_references"]=[x for x in item["drawing_references"] if drawing_caption(x["caption"])]
            cached.write_text(json.dumps(item,ensure_ascii=False,indent=2),encoding="utf-8")
            records.append(item);continue
        if not robots.can_fetch("LandscapeCaseStudy",row["url"]):continue
        try:
            payload=fetch(row["url"]);soup=BeautifulSoup(payload,"html.parser")
            content=soup.select_one(".s-post-content")
            if content is None:raise ValueError("Article body selector unavailable")
            title=soup.select_one("h1")
            paras=[clean_text(p.get_text(" ",strip=True)) for p in content.select("p") if clean_text(p.get_text(" ",strip=True))]
            fulltext="\n".join(paras)
            tags,credits=extract_article_credits(soup,content)
            drawing_refs=[]
            seen_img_urls=set()
            for para in content.select("p, figcaption"):
                caption=clean_text(para.get_text(" ",strip=True))
                if not drawing_caption(caption):continue
                resolved=resolve_caption_image(para, content, caption)
                if resolved is None:continue
                im, src=resolved
                enc=iri_to_uri(urljoin(BASE,src))
                if enc in seen_img_urls:continue
                seen_img_urls.add(enc)
                drawing_refs.append({"caption":caption,"image_url":enc,"width":im.get("width"),"height":im.get("height"),
                                     "status":"caption_candidate_not_visually_verified"})
            for im in content.select("img"):
                found=_valid_content_img(im, content)
                if found is None:continue
                _, src=found
                enc=iri_to_uri(urljoin(BASE,src))
                if enc in seen_img_urls:continue
                alt_title=clean_text(f"{im.get('alt', '')} {im.get('title', '')}")
                by_attr=drawing_caption(alt_title)
                by_url=bool(DRAWING_URL_PATTERN.search(unquote(enc)))
                if not (by_attr or by_url):continue
                seen_img_urls.add(enc)
                drawing_refs.append({"caption":alt_title if by_attr else Path(unquote(enc.split("?")[0])).stem,"image_url":enc,"width":im.get("width"),"height":im.get("height"),
                                     "status":"img_attr_candidate_not_visually_verified" if by_attr else "filename_candidate_not_visually_verified"})
            excerpts=[]
            for para in paras:
                if any(re.search(regex,para,re.I) for regex in TOPICS.values()) and re.search(r"[\u4e00-\u9fff]",para) and len(para)>35:
                    excerpts.append(para[:180])
                if len(excerpts)>=8:break
            item={"id":ident,**row,"title":clean_text(title.get_text(" ",strip=True)) if title else clean_text(row["title"]),
                  "checked_at":today,"page_sha256":hashlib.sha256(payload).hexdigest(),
                  "site_categories":tags,"designers":credits,
                  "topic_candidates":[name for name,regex in TOPICS.items() if re.search(regex,fulltext,re.I)],
                  "drawing_references":drawing_refs,"short_evidence_excerpts":excerpts,
                  "image_count":len(content.select("img")),"learning_status":"indexed_for_review",
                  "rights":"Study via original publication and credit designers; publication access does not confer reusable-asset rights",
                  "limits":"Topic tags and drawing captions are retrieval candidates, not confirmed visual geometry or code requirements"}
            cached.write_text(json.dumps(item,ensure_ascii=False,indent=2),encoding="utf-8");records.append(item)
            print(json.dumps({"id":ident,"title":item["title"],"drawing_candidates":len(drawing_refs)},ensure_ascii=False),flush=True)
        except Exception as e:
            failures.append({"url":row["url"],"reason":type(e).__name__+": "+str(e)[:150]})
        time.sleep(0.4)
    summary={"checked_at":today,"indexed":len(records),"candidate_count":len(candidates),"scope":"Bounded style-diverse batch, not whole site",
             "seed_categories":[x[0] for x in SEEDS],"failures":failures,"records":records,
             "queue":[r for r in candidates.values() if r["url"] not in {x["url"] for x in records}]}
    (a.output/"catalog.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    cards=[]
    for r in records:
        title=html.escape(r["title"]);tags=" · ".join(r["site_categories"]);topics=" · ".join(r["topic_candidates"])
        card=f'<article><h2><a href="{html.escape(r["url"],quote=True)}">{title}</a></h2><p>{html.escape(tags)}</p><p>{html.escape(topics)}</p><p>图纸候选 {len(r["drawing_references"])} 张 · 状态：已索引，待逐案核读</p><a href="cases/{r["id"]}.json">来源与图纸索引</a></article>'
        cards.append(card)
    document='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>mooool 景观案例学习库</title><style>body{font:16px/1.6 "Microsoft YaHei",sans-serif;max-width:1200px;margin:36px auto;padding:20px;background:#f5f4f0;color:#263e37}h2{font-size:19px}article{background:white;padding:20px;margin:14px 0;border-left:4px solid #597965}a{color:#216a69}input{padding:12px;width:80%;font:inherit}p{color:#52645c}</style><h1>mooool 景观案例学习库</h1><p>首批分类索引；设计经验、图纸证据和规范条文分别记录。专题核读见 Skill 的网站案例学习参考。</p><input placeholder="搜索类型、廊架、湿地、设计单位…" oninput="document.querySelectorAll(\'article\').forEach(x=>x.hidden=!x.textContent.toLowerCase().includes(this.value.toLowerCase()))">'+''.join(cards)+'</html>'
    (a.output/"index.html").write_text(document,encoding="utf-8")
    print(json.dumps({"indexed":len(records),"queue":len(summary["queue"]),"failures":len(failures)},ensure_ascii=False))


if __name__=="__main__":main()

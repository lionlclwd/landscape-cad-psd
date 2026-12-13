"""Read the public MOHURD standard-announcement listing; preserve only public evidence fields."""
import argparse
import concurrent.futures
import gzip
import json
import re
from pathlib import Path
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen
from bs4 import BeautifulSoup

from _io_utils import configure_utf8_stdio

BASE="https://www.mohurd.gov.cn"
ENDPOINT=BASE+"/api-gateway/jpaas-publish-server/front/page/build/unit"
QUERY={"parseType":"bulidstatic","webId":"86ca573ec4df405db627fdc2493677f3","tplSetId":"fc259c381af3496d85e61997ea7771cb","pageType":"column","tagId":"栏目-list","editType":"null","pageId":"Y53uSscFTKvrbHxaF9Cvp"}
TERMS=re.compile("园林|绿化|公园|无障碍|停车|车库|透水|海绵|建筑防火|消防设施|民用建筑通用|建筑与市政工程|防腐木|木结构|钢结构通用|膜结构")


def fetch(url):
    with urlopen(Request(url,headers={"User-Agent":"Mozilla/5.0"}),timeout=25) as r:
        b=r.read()
    return gzip.decompress(b) if b[:2]==b"\x1f\x8b" else b


def listing(page):
    q=dict(QUERY,paramJson=json.dumps({"pageNo":page,"pageSize":100}))
    result=json.loads(fetch(ENDPOINT+"?"+urlencode(q)))
    s=BeautifulSoup(result["data"]["html"],"html.parser")
    rows=[]
    for li in s.select("li"):
        link=li.select_one("a[href]")
        if not link:continue
        date=li.select_one(".date-info")
        title=link.get("title") or link.get_text(strip=True)
        rows.append({"title":title,"url":urljoin(BASE,link["href"]),"listing_date":date.get_text(strip=True) if date else None})
    return page, rows


def main():
    configure_utf8_stdio()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--pages",type=int,default=16)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    matches=[];all_rows=[];failures=[]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        pending={pool.submit(listing,i):i for i in range(1,a.pages+1)}
        for future in concurrent.futures.as_completed(pending):
            try:
                page,rows=future.result();all_rows+=rows;selected=[r for r in rows if TERMS.search(r["title"])];matches+=selected
                print(json.dumps({"page":page,"rows":len(rows),"matches":len(selected)},ensure_ascii=False),flush=True)
            except Exception as e:failures.append({"page":pending[future],"error":str(e)[:200]})
    unique={r["url"]:r for r in matches}
    report={"checked_at":"2026-12-09","listing":BASE+"/gongkai/fdzdgknr/bzgg/index.html",
            "pages_requested":a.pages,"entries_read":len(all_rows),"failures":failures,
            "records":sorted(unique.values(),key=lambda r:r["listing_date"] or "",reverse=True),
            "coverage":"Public announcement listing, first requested pages; not a complete registry of all effective standards"}
    (a.output/"announcement-index.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"matches":len(unique),"failures":failures}))


if __name__=="__main__":main()

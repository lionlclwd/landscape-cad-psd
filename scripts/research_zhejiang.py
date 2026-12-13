"""Read Zhejiang's public search API and save bounded, sanitized standard records."""
import argparse
import concurrent.futures
import hashlib
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

from bs4 import BeautifulSoup

from _io_utils import configure_utf8_stdio

ENDPOINT = "https://search.zj.gov.cn/api-gateway/jpaas-jsearch-web-server/interface/search/app/info"
HEADERS = {"User-Agent": "Mozilla/5.0"}


def public_url(value, base):
    url = urllib.parse.urljoin(base, value.replace('\\"', '').strip('"\\'))
    parts = urllib.parse.urlsplit(url)
    if any(key.lower() in ("token", "access_token", "sign", "signature", "key", "password") for key, _ in urllib.parse.parse_qsl(parts.query)):
        return None
    return url.replace("http://", "https://", 1)


def query(term, output, page_size, webid):
    params = {"q": term, "serviceId": "YcTOd1ftgC5dxzJ8RhCBN", "cateid": "6N89tbnrVTYIQK5jt7q3T", "p": "1", "pg": str(page_size), "sortType": "2", "pos": "title", "websiteid": "330000000000"}
    if webid:
        params["_cus_eq_webid"] = webid
    url = ENDPOINT + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=40) as response:
        payload = json.load(response)
    if not payload.get("success"):
        raise RuntimeError("Public search did not return success")
    records = []
    total = 0
    for category in payload.get("data", {}).get("appSearchResultBeanList", []):
        result = category.get("mapSearchResult", {}) or {}
        total += result.get("total", 0)
        for item in result.get("items", []):
            data = item["data"]
            title = data.get("title_str") or data.get("title_h") or BeautifulSoup(data.get("title", ""), "html.parser").get_text()
            if not any(word in title for word in ("标准", "规范", "规程", "导则", "指引", "指南", "技术规定")):
                continue
            source_url = public_url(data.get("url", ""), "https://jst.zj.gov.cn")
            if not source_url:
                continue
            content = "\n".join(str(v) for k, v in data.items() if "content" in k and isinstance(v, str))
            soup = BeautifulSoup(content.replace('\\"', '"'), "html.parser")
            links = []
            for anchor in soup.find_all("a", href=True):
                link = public_url(anchor["href"], source_url)
                if link:
                    links.append({"label": anchor.get_text(" ", strip=True), "url": link})
            try:
                for attachment in json.loads(data.get("jr_attaches", "[]")):
                    link = public_url(attachment.get("attachUrl") or attachment.get("url") or "", source_url)
                    if link and attachment.get("name"):
                        links.append({"label": attachment["name"], "url": link})
            except (ValueError, TypeError):
                pass
            records.append({"title": title, "url": source_url, "publisher": data.get("fbjg") or data.get("webname"), "document_number": data.get("filenumber"), "text": soup.get_text("\n", strip=True), "attachments": links})
    result = {"query": term, "source": url, "checked_at": "2026-12-09", "total_search_hits": total, "page_size": page_size, "records": records}
    (output / (re.sub(r'[^\w\-]', '_', term) + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"query": term, "total": total, "records": [{"title": r["title"], "url": r["url"], "excerpt": r["text"][:700]} for r in records]}, ensure_ascii=False), flush=True)
    return result


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("terms", nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--page-size", type=int, default=50)
    parser.add_argument("--webid", default="3162")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda term: query(term, args.output, args.page_size, args.webid), args.terms))


if __name__ == "__main__":
    main()

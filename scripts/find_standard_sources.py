"""Find candidate public standard sources; search results are discovery evidence only."""
import argparse
import concurrent.futures
import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from bs4 import BeautifulSoup

from _io_utils import configure_utf8_stdio


def search(query):
    url = "https://www.sogou.com/web?query=" + urllib.parse.quote(query)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=35) as response:
        raw = response.read()
        encoding = response.headers.get_content_charset() or "utf-8"
    try:
        page = raw.decode(encoding)
    except UnicodeDecodeError:
        page = raw.decode("gb18030", errors="replace")
    results = []
    soup = BeautifulSoup(page, "html.parser")
    for heading in soup.find_all(["h3", "h2"]):
        anchor = heading.find("a", href=True)
        if anchor:
            results.append({"url": urllib.parse.urljoin(url, anchor["href"]), "title": heading.get_text(" ", strip=True), "snippet": heading.parent.get_text(" ", strip=True)[:1600]})
    return {"query": query, "search_url": url, "results": results}


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queries", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    queries = [line.strip() for line in args.queries.read_text(encoding="utf-8").splitlines() if line.strip()]
    output = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(search, queries):
            output.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()

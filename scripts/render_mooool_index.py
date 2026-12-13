"""Render the locally reviewed article-header catalog without fetching article data."""
import argparse
import html
import json
from pathlib import Path

from _io_utils import configure_utf8_stdio


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('catalog', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    catalog = json.loads(args.catalog.read_text('utf-8'))
    cards = []
    for record in catalog['records']:
        title = html.escape(record['title'])
        url = html.escape(record['url'], quote=True)
        categories = ' · '.join(record.get('site_categories', []))
        designers = '、'.join(item['name'] for item in record.get('designers', []))
        topics = ' · '.join(record.get('topic_candidates', []))
        images = len(record.get('drawing_references', []))
        card = (
            f'<article><h2><a href="{url}">{title}</a></h2>'
            f'<p>文章分类：{html.escape(categories)}</p>'
            f'<p>设计方：{html.escape(designers)}</p>'
            f'<p>正文检索候选：{html.escape(topics)}</p>'
            f'<p>图注候选 {images} 张 · 来源已核，图片待逐张视觉核读</p>'
            f'<a href="cases/{record["id"]}.json">来源与图纸索引</a></article>'
        )
        cards.append(card)
    intro = (
        f'<p>{len(catalog["records"])}篇文章。文章分类和设计方来自文章页头。'
        '正文图注候选用于查找图片。候选图片不代表已逐图核验。</p>'
    )
    document = (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<title>mooool 景观案例学习库</title>'
        '<style>body{font:16px/1.6 "Microsoft YaHei",sans-serif;max-width:1200px;'
        'margin:36px auto;padding:20px;background:#f5f4f0;color:#263e37}'
        'h2{font-size:19px}article{background:white;padding:20px;margin:14px 0;'
        'border-left:4px solid #597965}a{color:#216a69}input{padding:12px;width:80%;'
        'font:inherit}p{color:#52645c}</style><h1>mooool 景观案例学习库</h1>'
        + intro
        + '<input placeholder="搜索分类、廊架、湿地、设计单位…" '
        'oninput="document.querySelectorAll(\'article\').forEach(x=>x.hidden='
        '!x.textContent.toLowerCase().includes(this.value.toLowerCase()))">'
        + ''.join(cards) + '</html>'
    )
    args.output.write_text(document, encoding='utf-8')
    print(f"Rendered {len(cards)} reviewed article records to {args.output.resolve()}")


if __name__ == '__main__':
    main()

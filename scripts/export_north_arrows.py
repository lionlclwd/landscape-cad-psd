"""Build the linked north symbols as an editable Photoshop sheet and individual assets."""
import argparse
import json
import subprocess
from pathlib import Path

from PIL import Image, ImageChops
from psd_tools import PSDImage
from psd_tools.constants import Resource

from _io_utils import configure_utf8_stdio
from north_arrow import PRESETS, build_symbol, check_symbol, symbol_colors
from prepare_print_board import apply_style_recipe, named_recipe, read, rectangle, write
from runtime_env import build_subprocess_env, discover_icc, discover_node, discover_powershell

SCRIPTS = Path(__file__).resolve().parent
REFERENCES = SCRIPTS.parent/'references'
PAPER = '样册 · 底色与色卡'
LABELS = '样册 · 可编辑文字'
TITLE = '景观彩平 - 十三套指北针'


def card_position(style, height):
    if style=='cloudwater-park':
        return 1440,0
    if style=='luminous-nightscape':
        return 1440,2*height
    return (int(style[-1])-1)*720,int(style[1])*height


def svg(group):
    content = ['<svg xmlns="http://www.w3.org/2000/svg" width="16mm" height="16mm" viewBox="0 0 240 240" fill-rule="evenodd">',
               f'<title>{group["name"]}</title>']
    for item in group['children']:
        paths = ['M'+' '.join(f'{point[0]:g},{point[1]:g}' for point in ring)+'Z' for ring in item['loops']]
        pivot = ''
        if item['name'] == '北向 N':
            horizontal, vertical = [(min(axis)+max(axis))/2 for axis in zip(*item['loops'][0])]
            pivot = f' data-pivot="{horizontal:g} {vertical:g}"'
        content.append(f'<path{pivot} fill="#{item["color"]}" d="{" ".join(paths)}"><title>{item["name"]}</title></path>')
    return '\n'.join([*content, '</svg>'])


def sheet(work, delivery, scale):
    if scale <= 0:
        raise ValueError('Print scale denominator must be positive')
    profiles = read(REFERENCES/'style-profiles.json')['profiles']
    if {row['id'] for row in profiles} != set(PRESETS):
        raise ValueError('North symbol and style inventories do not match')
    brief = dict(read(REFERENCES/'xincheng-print.json'), scale=scale)
    size = [2160, 4000]
    ink, light, accent = '203C35', 'F3F4EC', 'E0AA72'
    plates = [rectangle('分隔线', 0, 0, *size, 'D2D9D3'), rectangle('卷首', 0, 0, 1438, 798, ink),
              rectangle('标题短线', 65, 203, 97, 7, accent)]
    groups = [dict(name=PAPER, children=plates)]
    texts, entries = [], []

    def label(value, left, baseline, pt, color, font='NotoSansSC-Medium', **options):
        texts.append(dict(name=f'{len(texts)+1:02} · {value}', text=value, x=left, y=baseline, pt=pt,
                          font=font, color=color, **options))

    label('LANDSCAPE  /  01—13', 64, 93, 8, light, tracking=120)
    label('景观彩平', 61, 340, 25, light, 'NotoSerifSC-SemiBold', tracking=60)
    label('指北针', 61, 484, 29, light, 'NotoSerifSC-SemiBold', tracking=85)
    label('NORTH   ARROWS', 66, 566, 9, accent, tracking=175)
    label('四幅原板   /   十一列', 1345, 340, 10, light, align='right')
    label('暗底夜景   +   现代公园', 1345, 415, 10, light, align='right')
    label(f'样式对照     /     1 : {scale}     /     图面朝上示例', 66, 728, 7.3, light)
    for number, row in enumerate(profiles, 1):
        profile = row['id']
        cfg, recipe = apply_style_recipe(brief, named_recipe(None, profile))
        colors = symbol_colors(cfg['solid'], cfg['paint'])
        origin, top = card_position(profile,800)
        center = [origin+360, top+370]
        group = build_symbol(profile, colors, center, 512, 0)
        groups.append(group)
        plates.append(rectangle(row['name'], origin, top, 718, 798, colors['paper']))
        for index, role in enumerate(('ink', 'leaf', 'water', 'accent')):
            plates.append(rectangle(f'{number:02} · {role}', origin+506+index*39, top+63, 30, 15, colors[role]))
        label(f'{number:02}', origin+57, top+85, 9, colors['muted'], tracking=90)
        label(row['name'], center[0], top+672, 10.3, colors['ink'], 'NotoSerifSC-SemiBold', align='center', tracking=25)
        label(PRESETS[profile], center[0], top+738, 8, colors['muted'], align='center', tracking=200)
        entries.append(dict(style_id=profile, style=row['name'], preset=PRESETS[profile], center=center, colors=colors,
                            asset_case=recipe['asset_case'], filename=f'{number:02}-{row["name"]}-{PRESETS[profile]}'))
    job = dict(size=size, dpi=300, profile='sRGB IEC61966-2.1', icc=str(discover_icc()), document_title=TITLE,
               stage=str(work/'sheet.psd'), output=str(delivery/(TITLE+'.psd')), preview=str(delivery/(TITLE+'.png')),
               before=str(work/'before.png'), layers=groups, paths=[], type_group=LABELS, texts=texts, tree_count=0,
               staged_layer_count=True, reopen_in_ps=True, run_edit_probe=True,
               expected=dict(groups=len(groups)+1, shapes=sum(len(group['children']) for group in groups), texts=len(texts), pixels=0),
               linework_proof=dict(groups=[PAPER,LABELS], file=str(work/'symbols.png')),
               edit_shape=dict(group=groups[1]['name'], name='针尖', sample=[349,1150]))
    return job, entries


def publish(job, entries, delivery, scale):
    psd = PSDImage.open(job['output'])
    profile = psd.image_resources.get_data(Resource.ICC_PROFILE)
    image = Image.open(job['preview']).convert('RGB')
    before = Image.open(job['before']).convert('RGB')
    merged = psd.topil(apply_icc=False).convert('RGB')
    if any(ImageChops.difference(image, other).getbbox() for other in (before, merged)):
        raise ValueError('Photoshop composite mismatch')
    transparent = Image.open(job['linework_proof']['file']).convert('RGBA')
    for extension in ('SVG','PNG'):
        (delivery/extension).mkdir()
    for entry, group in zip(entries, job['layers'][1:], strict=True):
        center = entry['center']
        entry['readback'] = check_symbol(psd, group, center, 0)
        left, top = center[0]-256, center[1]-256
        tile = transparent.crop((left, top, left+512, top+512))
        bounds = tile.getchannel('A').getbbox()
        if not bounds or min(bounds[:2]) < 1 or max(bounds[2:]) > 511:
            raise ValueError('Missing or clipped transparent symbol: '+entry['filename'])
        tile.save(delivery/'PNG'/(entry['filename']+'.png'), icc_profile=profile, dpi=(812.8,812.8))
        source = build_symbol(entry['style_id'], entry['colors'], (120,120), 240, 0)
        (delivery/'SVG'/(entry['filename']+'.svg')).write_text(svg(source), encoding='utf-8')
    image.resize((1080,2000),Image.Resampling.LANCZOS).save(delivery/'指北针预设总览.jpg', quality=96, subsampling=0, icc_profile=profile)
    write(delivery/'预设索引.json', dict(scale=scale, sample_north='up_for_preview_only', count=len(entries), symbols=entries))


def save_sheet(work, job):
    write(work/'board.json', job)
    env = build_subprocess_env()
    subprocess.run([discover_node(), SCRIPTS/'stage_layered_psd.cjs', work/'board.json'], check=True, env=env)
    subprocess.run([discover_powershell(), '-NoProfile', '-File', SCRIPTS/'invoke_photoshop.ps1',
                    '-ScriptPath', SCRIPTS/'finish_layered_psd.jsx', '-JobPath', work/'board.json',
                    '-ReceiptPath', work/'receipt.json'], check=True, env=env)


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--scale', type=int, default=750)
    args = parser.parse_args()
    work, delivery = args.work.resolve(), args.output.resolve()
    job, entries = sheet(work, delivery, args.scale)
    work.mkdir(parents=True, exist_ok=False)
    delivery.mkdir(parents=True, exist_ok=False)
    save_sheet(work, job)
    publish(job, entries, delivery, args.scale)
    print(json.dumps(dict(output=str(delivery), count=len(entries), layers=job['expected']), ensure_ascii=False))


if __name__ == '__main__':
    main()

"""Render a shared shoreline fixture with the production CASE and surface pipeline."""
import argparse
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw
from psd_tools import PSDImage

from _io_utils import configure_utf8_stdio
from board_style import color_geometry
from export_north_arrows import REFERENCES, card_position, save_sheet
from north_arrow import symbol_colors
from prepare_print_board import apply_style_recipe, bind_board_case, named_recipe, read, rectangle, write
from reference_materials import material_statistics
from runtime_env import discover_icc
from site_light import build_global_lawn_lighting, effect_domains, mask_for, resolve_global_light
from style_asset_cases import BUNDLE, INDEX, RULES, load
from surface_finish import build_finishes, configure_finish, finish_pixels
from trained_plan_assets import bind_crowns, crown_shadows, crown_worker, material_pixels, material_tasks, material_worker, resolve_library
from verify_print_board import check_layer_pixels


BRIEF = REFERENCES/'xincheng-print.json'
TITLE = '景观彩平 - 十三套草坪与水面'
SIZE = (648, 388)
WINDOWS = dict(lawn=(38, 230, 194, 366), water=(480, 140, 636, 276))


def sample_library():
    materials = {row['id']: row for row in read((RULES.parent/load(REFERENCES/'style-profiles.json')['material_catalog']).resolve())['materials']}
    materials.update({key: dict(meta, path=str(BUNDLE/meta['file'])) for key, meta in load(INDEX)['tiles'].items()})
    park=load(REFERENCES/'modern-park-preset.json')
    materials.update({key:dict(meta,path=str(REFERENCES.parents[1]/park['directory']/meta['file']))
                      for key,meta in park['materials'].items()})
    return dict(materials=materials)


def scene(cfg, summary, size):
    width, height = size
    cfg.update(map_frame=[0, 0, width, height], map_offset=[0, 0], source_origin_px=[0, 0], legend=[], detail_linework=[])
    cfg['training']['surfaces'] = [rule for rule in cfg['training']['surfaces'] if rule.get('palette_role') in ('lawn', 'water')]
    cfg['training']['case_turf_deep_fields'] = {}
    bind_board_case(cfg, None, summary)
    shoreline = [[round(width*(.553+.116*math.sin(2*math.pi*index/100-.31)), 3), index*height/100] for index in range(101)]
    lawn = dict(name='F01 草坪', loops=[[[0, 0], *shoreline, [0, height]]], color=cfg['sites'])
    water = dict(name='W01 水面', loops=[[*shoreline, [width, height], [width, 0]]], color='679ABC')
    return dict(fields=[lawn], water_context=[water]), shoreline


def sample_pair(cfg, summary, library, size):
    geom, shoreline = scene(cfg, summary, size)
    finish = configure_finish(cfg, library)
    color_geometry(cfg, geom, {})
    domains = effect_domains(cfg, geom)
    ppm = cfg['dpi']/25.4*1000/cfg['scale']
    assembled = Image.new('RGBA', size)
    for domain, group in [('water', 'water_context'), ('lawn', 'fields')]:
        mask = mask_for(*domains[domain], cfg['map_frame'])
        assembled.paste('#'+geom[group][0]['color'], (0, 0, *size), mask)
        rule = next(row for row in cfg['training']['surfaces'] if row['palette_role'] == domain)
        if rule.get('finish_opacity'):
            layer, box = material_pixels(library['materials'][rule['asset']]['path'], rule, geom[group], [], ppm)
            layer.putalpha(layer.getchannel('A').point(lambda value: round(value*rule['finish_opacity']/255)))
            assembled.alpha_composite(layer, box[:2])
        result = finish_pixels(finish, domain, mask, cfg['map_frame'], ppm, cfg['dpi'])
        if result:
            assembled.alpha_composite(*result)
    ImageDraw.Draw(assembled).line([tuple(point) for point in shoreline], fill='white', width=2)
    return assembled.convert('RGB')


def _lab(rgb):
    values = np.asarray(rgb, dtype=float)/255
    linear = np.where(values <= .04045, values/12.92, ((values+.055)/1.055)**2.4)
    transform = [[.4124564, .3575761, .1804375], [.2126729, .7151522, .0721750], [.0193339, .1191920, .9503041]]
    normalized = np.dot(transform, linear)/[.95047, 1, 1.08883]
    threshold = 6/29
    red, green, blue = np.where(normalized > threshold**3, np.cbrt(normalized), normalized/(3*threshold**2)+4/29)
    return np.array([116*green-16, 500*(red-green), 200*(green-blue)])


def measurements(image, targets):
    metrics = {}
    for domain, window in WINDOWS.items():
        crop = image.crop(window).convert('RGB')
        stats = material_statistics(crop)
        target = np.array(list(bytes.fromhex(targets[domain])))
        low, high = stats['luminance_p10_p90']
        stats.update(target_hex=targets[domain], max_channel_error=int(np.abs(np.array(stats['rgb_median'])-target).max()),
                     delta_e76=round(float(np.linalg.norm(_lab(stats['rgb_median'])-_lab(target))), 2),
                     contrast_p90_p10=round(high-low, 2))
        metrics[domain] = stats
    return metrics


def sample_layers(cfg, summary, folder):
    folder.mkdir()
    geom, shoreline = scene(cfg, summary, SIZE)
    frame = cfg['map_frame']
    library = resolve_library(BRIEF, cfg)
    profile = configure_finish(cfg, library)
    color_geometry(cfg, geom, {})
    domains = effect_domains(cfg, geom)
    trees = [dict(handle=f'{number:X}', center=[left, top], r=radius) for number, (left, top, radius) in
             enumerate([(93, 78, 56), (191, 71, 48), (140, 143, 47), (245, 127, 36), (66, 154, 33)])]
    for task in bind_crowns(trees, cfg, library, folder):
        crown_worker(task)
    light = resolve_global_light(cfg, trees)
    layers = [*geom['water_context'], *geom['fields']]
    layers.extend(material_worker(task) for task in material_tasks(cfg, geom, library, folder, domains=domains).values())
    layers.extend(build_finishes(cfg, domains, folder))
    lighting, _ = build_global_lawn_lighting(cfg, geom, domains, trees, [], library, folder, light)
    layers.extend(lighting)
    layers.append(dict(name='岸线 · 白线', color='FFFFFF', loops=[shoreline+[[point[0]+2,point[1]] for point in shoreline[::-1]]]))
    layers.append(crown_shadows(trees, frame, folder/'shadow.png', cfg['training'].get('shadow_preset'), light))
    layers.extend(dict(name=f'{tree["handle"]} · {tree["asset_id"]}', file=tree['stamp'], left=tree['left'], top=tree['top'],
                       layer_opacity=tree['layer_opacity']) for tree in trees)
    return layers, profile


def sheet(work, delivery, scale):
    brief = dict(read(BRIEF), scale=scale)
    size = [2160, 3100]
    ink, paper, accent = '203C35', 'F3F4EC', 'E0AA72'
    plates = [rectangle('分隔', 0, 0, *size, 'CED7D0'), rectangle('卷首', 0, 0, 1438, 618, ink),
              rectangle('题眉', 60, 161, 95, 7, accent)]
    groups = [dict(name='底纸与色标', children=plates)]
    texts, entries = [], []

    def label(value, left, top, pt, color, font='NotoSansSC-Medium', **options):
        texts.append(dict(name=f'{len(texts)+1:02} · {value}', text=value, x=left, y=top, pt=pt, color=color, font=font, **options))

    label('LANDSCAPE  /  01—13', 58, 87, 8, paper, tracking=120)
    label('草坪与水面', 54, 308, 25, paper, 'NotoSerifSC-SemiBold', tracking=55)
    label('LAWN    /    WATER', 60, 405, 9.3, accent, tracking=165)
    label('四幅原板   /   十一列', 1345, 277, 10, paper, align='right')
    label('暗底夜景   +   现代公园', 1345, 351, 10, paper, align='right')
    label(f'同岸线  ·  同树位      /      1 : {scale}      /      质感校样', 58, 553, 7.4, paper)
    for number, style in enumerate(read(REFERENCES/'style-profiles.json')['profiles'], 1):
        profile = style['id']
        cfg, summary = apply_style_recipe(brief, named_recipe(None, profile))
        layers, finish = sample_layers(cfg, summary, work/profile)
        tones = finish['targets']
        colors = symbol_colors(cfg['solid'], cfg['paint'])
        left, top = card_position(profile,620)
        origin = left+36, top+109
        plates.append(rectangle(style['name'], left, top, 718, 618, cfg['solid']))
        plates.extend(rectangle(f'{number:02} {role}', left+600+index*46, top+49, 38, 23, tones[role])
                      for index, role in enumerate(('lawn', 'water')))
        label(f'{number:02}', left+36, top+73, 8.7, colors['muted'], tracking=45)
        label(style['name'], left+108, top+74, 9.7, colors['ink'], 'NotoSerifSC-SemiBold')
        label('草坪  /  '+finish['lawn'], left+36, top+564, 7.3, colors['muted'])
        label('水面  /  '+finish['water'], left+684, top+564, 7.3, colors['muted'], align='right')
        for item in layers:
            if 'loops' in item:
                item['loops'] = [[[point[0]+origin[0], point[1]+origin[1]] for point in ring] for ring in item['loops']]
            else:
                item['left'] += origin[0]
                item['top'] += origin[1]
        group_name = f'{number:02} · {style["name"]}'
        groups.append(dict(name=group_name, children=layers))
        entries.append(dict(group=group_name, origin=origin, finish=finish, source=summary.get('source_case')))
        print('Prepared', group_name, finish['case_id'], flush=True)
    shapes = sum('loops' in item for group in groups for item in group['children'])
    pixels = sum('file' in item for group in groups for item in group['children'])
    job = dict(size=size, dpi=300, profile='sRGB IEC61966-2.1', icc=str(discover_icc()), document_title=TITLE,
               stage=str(work/'stage.psd'), output=str(delivery/(TITLE+'.psd')), preview=str(delivery/(TITLE+'.png')),
               before=str(work/'before.png'), layers=groups, paths=[], type_group='可编辑题签', texts=texts, tree_count=0,
               staged_layer_count=True, reopen_in_ps=True, run_edit_probe=True,
               expected=dict(groups=len(groups)+1, shapes=shapes, texts=len(texts), pixels=pixels),
               edit_shape=dict(group=groups[0]['name'], name='题眉', sample=[86, 164]))
    return job, entries


def publish(job, entries, delivery, scale):
    psd = PSDImage.open(job['output'])
    preview = Image.open(job['preview']).convert('RGB')
    for comparison in (Image.open(job['before']).convert('RGB'), psd.topil(apply_icc=False).convert('RGB')):
        if ImageChops.difference(preview, comparison).getbbox():
            raise ValueError('Sheet composite changed after Photoshop reopen')
    samples = delivery/'单款原尺寸'
    samples.mkdir()
    for entry, expected in zip(entries, job['layers'][1:], strict=True):
        group, = [row for row in psd if row.name == entry['group']]
        for layer, item in zip(group, expected['children'], strict=True):
            if layer.name != item['name'] or not layer.is_visible() or abs(layer.opacity-item.get('layer_opacity',255)) > 1:
                raise ValueError('Missing or changed sample layer: '+layer.name)
            if item.get('file'):
                with Image.open(item['file']) as source:
                    check_layer_pixels(layer, source, item['left'], item['top'])
        left, top = entry['origin']
        image = preview.crop((left, top, left+SIZE[0], top+SIZE[1]))
        image.save(samples/(group.name+'.png'), dpi=(300, 300), icc_profile=preview.info.get('icc_profile'))
        entry['measurements'] = measurements(image, entry['finish']['targets'])
    preview.resize((1296, 1860), Image.Resampling.LANCZOS).save(delivery/'草坪与水面预设总览.jpg', quality=97, subsampling=0)
    write(delivery/'质感索引.json', dict(scale=scale, sample_size=SIZE, windows=WINDOWS, tiles=entries))


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--scale', type=int, default=750)
    args = parser.parse_args()
    work, delivery = args.work.resolve(), args.output.resolve()
    work.mkdir(parents=True, exist_ok=False)
    delivery.mkdir(parents=True, exist_ok=False)
    job, entries = sheet(work, delivery, args.scale)
    save_sheet(work, job)
    publish(job, entries, delivery, args.scale)
    print(json.dumps(job['expected']))


if __name__ == '__main__':
    main()

"""Compile the supplied full-size style boards and the independent park PSD into render profiles."""
import hashlib
import io
import json

from PIL import Image, ImageStat
from psd_tools import PSDImage

from style_asset_cases import BUNDLE, INDEX, RULES, SKILL, load


BOARD_ART = {
    'watercolor-depth': ('水彩虚实', '浅灰城市底、清晰与虚化两档树冠，透白黄绿笔触和静青水面。', '水彩 淡彩 留白 低饱和 浅底 虚化冠 竞赛', 'watercolor_soft_wash', 'EEEEEE', 'AC793C', .26, 3.2),
    'soft-canopy': ('柔冠灰铺', '柔边单冠、黄橄榄细粒草地、暖灰硬地和炭灰特色铺装。', '柔冠 暖灰 灰铺 街道 硬景 城市广场', 'modular_stone_textured', 'CBC4BA', '817C35', .55, 2.2),
    'muted-green-ivory': ('灰绿米白', '大小分级的灰绿圆冠，米白与浅米黄铺装，整块灰蓝静水。', '米白 灰绿 圆冠 建筑 浅底 简约 扁平', 'flat_vector_clean', 'F7F4EC', '718454', .44, 1.8),
    'olive-courtyard': ('橄榄庭园', '橄榄深浅单株与草毡分层，黄绿短草与亮蓝池水。', '庭园 庭院 橄榄 花园 细部 小尺度 写实', 'photorealistic_textured', 'EDE9E2', 'B58D37', .58, 2.7),
    'woodland-pond': ('林下青潭', '柔边透叠树冠，青绿林底与蓝绿水光，竹丛只用于有依据的种植面。', '林下 青潭 山林 竹林 山地 拼贴 山水', 'watercolor_soft_wash', 'DCDBD5', '4A765C', .34, 5.5),
    'light-leaf-border': ('浅叶花境', '浅叶与暖叶穿插，黄绿花境草毡，深蓝静池与灰石材对比。', '浅叶 花境 暖叶 花带 黄绿 花坛', 'photorealistic_textured', 'C4C1B9', 'AA4759', .41, 2.6),
    'round-canopy-garden': ('圆冠碧园', '叠色圆冠和多级绿色草坪，浅米石路衬托亮蓝碎波。', '圆冠 拼贴 碧园 公园 园林 喷泉 鲜绿', 'collage_graphic', 'DFD3B5', '927744', .36, 2.4),
    'fine-leaf-lawn': ('细叶条坪', '红褐暖冠和通透细叶并置，纵向修剪纹、灰铺与靛蓝镜水。', '细叶 红叶 条纹 条坪 入口 建筑 广场', 'minimalist_matte_paper', 'D4D3CF', '8A5346', .32, 1.7),
    'warm-canopy-court': ('团冠暖庭', '亮绿、深绿、灰绿与金黄团冠，细粒绿地、暖米路面和灰蓝静水。', '住宅 浓绿 团冠 暖庭 小区 灰绿 实景 公园', 'photorealistic_textured', 'E1D6B3', '997338', .43, 2.0),
    'blue-lake-ripples': ('湖蓝涟漪', '疏透深冠和橙红点景，明亮短草、深色灌丛与钴蓝环波。', '滨水 生态 湖蓝 涟漪 湖景 写实 水岸 湖畔', 'photorealistic_textured', 'D4CAC4', 'BE542A', .57, 2.5),
    'round-canopy-minimal': ('圆冠留白', '图解圆冠、柔黄绿草坪，白色曲线园路衬托暗青水面。', '图解 留白 小清新 矢量 扁平 曲线 建筑', 'flat_vector_clean', 'E5E2D6', 'C66E36', .48, 1.6),
}

PARK_TILES = {
    'PARK-GROUND-1': ([11, 0], [6239, 2759, 6399, 2919], '绿地肌理-深'),
    'PARK-GROUND-3': ([11, 3], [4702, 1908, 4918, 2124], '绿地肌理-浅'),
    'PARK-WATER': ([10, 0], [5480, 1660, 5864, 2044], '水体-浅'),
    'PARK-DEEP': ([10, 1], [2404, 951, 2654, 1201], '水体-深'),
    'PARK-MAX': ([10, 2], [2508, 814, 2536, 842], '水体-max'),
    'PARK-GLINT': ([10, 3], [5240, 1980, 5760, 2216], '细节'),
    'PARK-PLAZA': ([5], [2750, 676, 3190, 1090], '广场铺装'),
    'PARK-PATH': ([4], [5704, 2236, 5776, 2308], '园路铺装'),
    'PARK-ENTRY': ([3], [6024, 1470, 6340, 1786], '次入口铺装'),
    'PARK-WALK': ([9], [4470, 3070, 4626, 3226], '人行通道'),
}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, document):
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2)+'\n', encoding='utf8')


def median(path):
    with Image.open(path) as image:
        return bytes(ImageStat.Stat(image.convert('RGB')).median).hex().upper()


def signature(image):
    from select_landscape_style import image_features
    image.thumbnail((1200,900),Image.Resampling.LANCZOS)
    buffer=io.BytesIO()
    image.save(buffer,format='PNG')
    features=image_features(buffer)
    return {key:features[key] for key in ('mean_saturation','mean_brightness','brightness_p10','brightness_p90',
            'chromatic_coverage','edge_density','texture_energy','neutral_pixel_ratio','white_pixel_ratio',
            'total_green_ratio','total_blue_ratio','dark_pixel_ratio','warm_earth_ratio')}


def park_catalog():
    manifest = json.loads(RULES.with_name('modern-park-plants.json').read_text('utf8'))
    source = SKILL.parent/manifest['source']
    if digest(source) != manifest['source_sha256']:
        raise ValueError('The reviewed park PSD has changed')
    document = PSDImage.open(source)
    merged = document.topil().convert('RGB')
    directory = SKILL.parent/manifest['directory']
    for key, (indices, box, expected) in PARK_TILES.items():
        layer = document
        for index in indices:
            layer = layer[index]
        if layer.name != expected:
            raise ValueError('Different source layer: '+key)
        left, top, right, bottom = box
        raw = layer.topil().convert('RGBA').crop((left-layer.left, top-layer.top, right-layer.left, bottom-layer.top))
        if key != 'PARK-GLINT' and raw.getchannel('A').getextrema() != (255, 255):
            raise ValueError('Sample overlaps a boundary: '+key)
        appearance = bool(list(layer.effects))
        sample = merged.crop(box) if appearance else raw if key == 'PARK-GLINT' else raw.convert('RGB')
        output = directory/(key.replace('PARK-GROUND','PARK-TURF')+'.png')
        sample.save(output)
        manifest['materials'][key] = dict(file=output.name, sha256=digest(output), layer_path=indices,
                                          layer_id=layer.layer_id, layer_name=expected, bbox_px=box,
                                          sampling='saved_composite' if appearance else 'stored_pixels')
    for key, item in manifest['materials'].items():
        if digest(directory/item['file']) != item['sha256']:
            raise ValueError('Park surface changed: '+key)
        item['median'] = median(directory/item['file'])
        item['case'] = 'psd/1174578184'
        item['category'] = key
    manifest['name'] = '云水白枝'
    manifest['ground_samples'] = {}
    for role, key in [('planting_hex','PARK-GROUND-2'), ('site_base_hex','PARK-GROUND-3')]:
        record=manifest['materials'][key]
        with Image.open(directory/record['file']) as sample:
            target=bytes.fromhex(record['median'])
            offset=min(range(sample.width*sample.height),key=lambda number:sum(abs(value-goal) for value,goal in
                       zip(sample.getpixel((number%sample.width,number//sample.width)),target)))
            point=(offset%sample.width,offset//sample.width)
            manifest['ground_samples'][role]=[key,*point]
            record['anchor_hex']=bytes(sample.getpixel(point)).hex().upper()
    manifest['species_symbols'] = {'香樟':'PARK-GREEN','桂花':'PARK-GREEN','银杏':'PARK-LIGHT','鸡爪槭':'PARK-LIGHT',
                                    '广玉兰':'PARK-GREY','紫薇':'PARK-LIGHT','雪松':'PARK-NEEDLE'}
    catalog = RULES.with_name('modern-park-preset.json')
    save(catalog, manifest)
    return manifest, digest(catalog), signature(merged)


def compile_profiles():
    path = RULES.with_name('style-profiles.json')
    data = json.loads(path.read_text('utf8'))
    night, = [row for row in data['profiles'] if row['id']=='luminous-nightscape']
    rules = load(RULES)
    index = load(INDEX)
    profiles = []
    for profile, values in BOARD_ART.items():
        title, description, terms, medium, paving, accent, opacity, blur = values
        key = rules['profiles'][profile]
        sheet, case = key.split('/')
        spec = rules['sheets'][sheet][case]
        record = index['cases'][key]
        roles = record['roles']
        board, column = int(profile[1]), int(profile[-1])
        left,right=(0,1580,3250,4961)[column-1:column+1]
        with Image.open(SKILL.parent/record['preview']) as original:
            descriptor=signature(original.crop((left+50,2370,right-57,3425)))
        def swatch(role):
            return median(BUNDLE/index['tiles'][roles[role]['tile']]['file'])
        def crowns(paths):
            return ['TREE-'+sheet+'-'+item for item in paths]
        lawn_role = 'LAWN' if 'LAWN' in roles else 'SHRUB'
        if 'PAVE-general' in roles:
            paving = swatch('PAVE-general')
        name = f'图{board}-{column} · {title}'
        aliases = [f'图{board}第{column}列', f'图{board} CASE {case.upper()}', f'图{board}-{column}', title,
                   f'图{"一二三四"[board-1]}第{"一二三"[column-1]}列', f'{sheet}/{case}', spec['name'],profile]
        materials = {'primary_paving':['MAT-0351','MAT-0347']}
        plant = dict(small_crowns=crowns(spec.get('small',spec.get('soft',spec['base']))),
                     large_crowns=crowns(spec['base']),accent_crowns=crowns(spec.get('warm',[])))
        preset = dict(paper_bg_hex='FFFFFF', site_base_hex=swatch(lawn_role), planting_hex=swatch('SHRUB'),
                      water_hex=swatch('WATER'), paving_hex=paving, warm_paving_hex=paving, accent_hex=accent,
                      texture_mode=medium, linework_tint_hex='FFFFFF', linework_weight_scale=1,
                      shadow_opacity=opacity, shadow_blur_px=blur, shadow_offset_ratio=[.27,-.32],
                      surface_opacity_range=[.96,1], saturation_target_band=[.02,.5], photoshop_steps=[description])
        profiles.append(dict(id=profile,name=name,aliases=aliases,axis='render_medium',match_phrases=terms.split(),
                             visual_direction=description,prompt=description,prompt_cues=[description],
                             source_id=key,source_board=board,source_column=column,lawn_role=lawn_role,image_signature=descriptor,
                             material_roles=materials,plant_roles=plant,render_preset=preset))
    night['source_id'] = 'native/night'
    profiles.append(night)
    park, fingerprint, descriptor = park_catalog()
    samples = park['materials']
    colors = {role: samples[key].get('anchor_hex',samples[key]['median']) for role,key in [('site_base_hex','PARK-GROUND-3'),
              ('planting_hex','PARK-GROUND-2'),('water_hex','PARK-WATER'),('paving_hex','PARK-PLAZA'),('warm_paving_hex','PARK-PATH')]}
    regular = ['PARK-GREEN','PARK-LIGHT','PARK-GREY']
    description = '现代公园原图。三阶草坪、蓝灰云纹池水与白色枝脉，灰色错缝广场和碎石园路。'
    profiles.append(dict(id='cloudwater-park',name=park['name'],aliases=['现代公园','云水白枝','1174578184','现代公园原板','公园PSD','cloudwater-park'],
                         axis='render_medium',match_phrases=['现代公园','白枝','白色枝脉','云纹池水','现代彩平图'],
                         visual_direction=description,prompt=description,prompt_cues=[description],source_id='psd/1174578184',
                         catalog='modern-park-preset.json',catalog_sha256=fingerprint,image_signature=descriptor,
                         material_roles={'lawn':['PARK-GROUND-3','PARK-GROUND-2','PARK-GROUND-1'],
                                         'water':['PARK-WATER','PARK-DEEP','PARK-MAX','PARK-GLINT'],
                                         'paving':['PARK-PLAZA','PARK-PATH','PARK-ENTRY','PARK-WALK']},
                         plant_roles=dict(small_crowns=regular,large_crowns=regular,accent_crowns=['PARK-FOCAL','PARK-NEEDLE']),
                         render_preset=dict(**colors,paper_bg_hex='FFFFFF',accent_hex='C6A254',texture_mode='photorealistic_textured',
                                            linework_tint_hex='FFFFFF',linework_weight_scale=1,shadow_opacity=.83,shadow_blur_px=0,
                                            shadow_offset_ratio=[-.34,.26],surface_opacity_range=[.94,1],saturation_target_band=[.04,.45],
                                            photoshop_steps=[description,'按树冠原层恢复 37° 可编辑投影。'])))
    if {row['source_id'] for row in profiles if row.get('source_board')} != set(index['cases']):
        raise ValueError('Incomplete source coverage')
    data.update(version=5,as_of='2026-12-12',updated_at='2026-12-12',profiles=profiles,
                scope='四张原板逐列锁定，另含原夜景与独立现代公园 PSD。打印比例不换列。')
    data['matching'].update(dual_axis=False,score_method='按原板图号与列号、名称或图面特征匹配，禁止跨列混用。')
    save(path, data)
    load.cache_clear()


if __name__=='__main__':
    compile_profiles()

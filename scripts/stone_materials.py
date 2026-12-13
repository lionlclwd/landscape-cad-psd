"""Select an audited paving map from the native material catalog."""
import hashlib
import json
import math
import os
import re
from pathlib import Path


CATALOG = Path(__file__).resolve().parents[1] / 'assets/stone-materials/catalog.json'
FAMILIES = ('花岗岩', '青石', '石灰石', '砂岩', '玄武岩', '火山岩', '板岩', '斑岩', '大理石', '石英岩', '小料石')
SCENES = ('产业园', '产区', '厂区', '园区', '办公', '生物医药', '科技园', '广场', '校园', '生命科学园', '深圳湾一号',
          '滨水', '滨江', '码头', '商业街', '住宅', '庭院', '酒店', '园路', '历史更新', '老街', '旧城', '古镇', '乡村石路')


def lookup(query):
    text = query.casefold().replace('花岗石', '花岗岩').replace('石灰岩', '石灰石')
    if re.search('不要|不用|不想|不是|别用|排除|禁用|去掉|除外|不采用|多种|两套', text):
        return {'status': 'review', 'reason': '含否定或分区条件，先筛除禁用项，再用正向关键词查询。'}
    catalog = Path(os.environ['LANDSCAPE_STONE_CATALOG']).resolve() if os.environ.get('LANDSCAPE_STONE_CATALOG') else CATALOG
    rows = json.loads(catalog.read_text('utf-8-sig'))['materials']
    requested = set(re.findall('mat-\\d+', text))
    kinds = {kind for kind in FAMILIES if kind in text}
    pure = re.search('无缝|无板缝|无拼缝|纯石纹|纯纹|另排|已有板缝', text)
    candidates = []
    for row in rows:
        stone = row.get('stone')
        if not stone or stone.get('license') != 'CC0-1.0' or not row.get('visual_audited') or row.get('duplicate_of') or row.get('error') or row.get('avoid_for_large_fill'):
            continue
        if kinds and stone['family'] not in kinds:
            continue
        matched = [word for word in stone['keywords'] if word.casefold() in text]
        if requested:
            if row['id'].casefold() not in requested:
                continue
            matched = [row['id']]
        if not matched:
            continue
        specific = [word for word in matched if word not in FAMILIES and not any(scene in word for scene in SCENES)]
        scenes = [word for word in matched if any(scene in word for scene in SCENES)]
        score = (max(map(len, specific), default=0), max(map(len, scenes), default=0), len(matched), not stone['joints'])
        candidates.append((score, row, matched))
    candidates.sort(key=lambda item: item[0], reverse=True)
    if not candidates:
        return {'status': 'review', 'reason': '无匹配的已核新素材，不用旧图或相似石种替代。'}
    if len(kinds) > 1 or len(requested) > 1 or (len(candidates) > 1 and candidates[0][0] == candidates[1][0]):
        return {'status': 'review', 'options': [item[1]['id'] for item in candidates], 'reason': '请明确一种或指定分区。'}
    _, row, matched = candidates[0]
    if pure and row['stone']['joints']:
        return {'status': 'review', 'reason': '目标色纹只有带缝图案，不替换为其他色号。'}
    path = (catalog.parent / row['path']).resolve()
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if row['asset_key'] != 'sha256:' + digest or row['sha256'] != digest:
        raise ValueError('原生库图像指纹不一致，请重新核验 ' + row['id'])
    return dict(status='ok', asset=row['id'], asset_key=row['asset_key'], path=str(path), matched=matched,
                caution=row['visual_caution'], **row['stone'])


def bind_paving(cfg):
    spec = cfg.get('stone_paving')
    if spec is None:
        return
    choice = lookup(spec['query'])
    if choice['status'] != 'ok':
        raise ValueError(choice['reason'])
    if spec.get('asset_key') != choice['asset_key']:
        raise ValueError('石材未锁定或选材结果已改变，请先用 stone 核准 asset_key')
    if choice['joints'] and spec.get('pattern_preview') is not True:
        raise ValueError('带缝样图仅用于图案预览，已有 CAD 板缝时须使用纯石纹')
    repeat = spec.get('display_repeat_m')
    if type(repeat) not in (int, float) or not math.isfinite(repeat) or repeat <= 0:
        raise ValueError('请核定整张纹理的表现周期 display_repeat_m，不是单板长度')
    anchor = spec.get('texture_anchor_px')
    if not isinstance(anchor, list) or len(anchor) != 2 or not all(type(value) is int for value in anchor):
        raise ValueError('须提供统一起铺点的图幅像素坐标 texture_anchor_px')
    surfaces = [rule for rule in cfg['training']['surfaces'] if rule.get('role') == 'stone_paving']
    if not surfaces:
        raise ValueError('未标明 stone_paving 铺装面，不以颜色猜测石材范围')
    for rule in surfaces:
        for field in ('tone', 'contrast', 'case_role', 'native_material_role', 'case_flat_fill', 'reference_sample',
                      'use_face_tone', 'original_turf_tile', 'finish_opacity'):
            rule.pop(field, None)
        rule.update(asset=choice['asset'], asset_key=choice['asset_key'], material_path=choice['path'], mirror=False, opacity=1.0,
                    display_repeat_m=repeat, texture_anchor_px=anchor)

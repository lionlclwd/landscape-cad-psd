"""Paired turf and water treatments keyed by the existing rendering owner."""


def _pair(lawn, water, turf_rms, water_rms, canopy, wash):
    return dict(lawn=lawn, water=water, turf_rms=turf_rms, water_rms=water_rms, canopy=canopy, wash=wash)


FINISHES = {
    'p1_1': _pair('透白灌木底', '清青静水', 25, 0, .46, 0),
    'p1_2': _pair('橄榄砂粒', '铅青静水', 16, 0, .84, 0),
    'p1_3': _pair('灰绿灌木底', '炭蓝静水', 0, 0, .48, 0),
    'p2_1': _pair('浅黄草毡', '天蓝池光', 9, 9, .92, .24),
    'p2_2': _pair('林下灌木底', '松石水晕', 9, 13, .72, .27),
    'p3_1': _pair('柠黄碎草', '黛蓝静池', 13, 0, .93, 0),
    'p3_2': _pair('圆冠叠草', '碧池碎光', 9, 12, .76, .27),
    'p3_3': _pair('纵剪条坪', '靛蓝镜水', 7, 0, .62, 0),
    'p4_1': _pair('细绒草甸', '蓝灰静水', 14, 0, .86, 0),
    'p4_2': _pair('彩点短草', '钴蓝环波', 26, 8, 1, .19),
    'p4_3': _pair('黄绿柔草', '深青静水', 10, 0, .65, 0),
    'dark_nightscape': _pair('暗绒草地', '青蓝夜波', 2.4, 1.7, .72, .32),
    'modern_park': _pair('明暗三阶草', '云纹深浅池', 11, 17, .94, .18),
}


def finish_info(profile):
    pair = FINISHES[profile]
    return dict(style_id=profile, lawn=pair['lawn'], water=pair['water'])

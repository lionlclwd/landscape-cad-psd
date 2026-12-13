"""Registered stone layout in the project's local metre frame."""
import math

from shapely import affinity, intersection, union_all
from shapely.geometry import box


def check_bindings(stone_ids, bindings, *, user_requested_multiple=False):
    identifiers = list(stone_ids)
    expected = set(identifiers)
    if not expected or len(expected) != len(identifiers) or set(bindings) != expected or any(
            not isinstance(value, str) or not value.strip() for value in [*identifiers, *bindings.values()]):
        raise ValueError('石材范围与模板绑定不一致')
    if user_requested_multiple is not True and len(set(bindings.values())) > 1:
        raise ValueError('全场石材默认共用一种模板，分区换样须由用户明确指定')


def repeat_cell(width, step):
    rows = [[], [], []]
    for index in range(49):
        phase = (index + 2) % 8
        shift = (0, 1, 2, 1, 1, 0, -1, -2, -1, 0, 1, 1)[index % 12]
        limits = [0, 8 + index // 6 % 4 * 2 + shift, 28 - index // 7 % 3 * 3 + shift, 40]
        colors = [(0, 2, 0, 1, 0, 2, 1, 0)[phase], (1, 0, 2, 0, 2, 1, 0, 1)[phase], (2, 0, 1, 0, 1, 0, 2, 0)[phase]]
        row = [tone for left, right, tone in zip(limits, limits[1:], colors) for _ in range(right-left)]
        run, offset = divmod(index, 5)
        start = (2, 8, 12, 4, 16, 9, 7, 13, 1, 10)[run] + 6 * offset
        if offset <= 2:
            row[start+1:start+6] = [0] * 5
        if 1 <= offset <= 3:
            row[start-6:start+1] = [2] * 7
        left = 0
        for right in range(1, 41):
            if right == 40 or row[right] != row[left]:
                rows[row[left]].append(box(left * step, index * width, right * step, (index+1) * width))
                left = right
    return [union_all(patches) for patches in rows]


def grey_stagger_layout(surface, anchor, *, width, step):
    if not surface.is_valid or surface.is_empty or not all(math.isfinite(value) and value > 0 for value in (width, step)):
        raise ValueError('须提供有效石材面和正的米制模数')
    left, bottom, right, top = surface.bounds
    origin_east, origin_north = anchor
    period_east, period_north = 40 * step, 49 * width
    cell = repeat_cell(width, step)
    pieces = [[], [], []]
    for column in range(math.floor((left-origin_east)/period_east), math.ceil((right-origin_east)/period_east)):
        east = origin_east + column * period_east
        for row in range(math.floor((bottom-origin_north)/period_north), math.ceil((top-origin_north)/period_north)):
            north = origin_north + row * period_north
            clip = surface.intersection(box(east, north, east+period_east, north+period_north)).buffer(0)
            if clip.area == 0:
                continue
            for tone, region in enumerate(cell):
                shifted = affinity.translate(region, east, north)
                pieces[tone].append(intersection(shifted, clip, grid_size=.000001).buffer(0))
    result = [union_all(parts, grid_size=.000001) for parts in pieces]
    covered = union_all(result)
    tolerance = max(.00001, surface.length * .000002)
    if covered.symmetric_difference(surface).area > tolerance or sum(region.area for region in result)-covered.area > tolerance:
        raise ValueError('分色面有漏铺或叠铺')
    return result

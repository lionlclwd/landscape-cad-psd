import math
from pathlib import Path
import sys
import unittest
from xml.etree import ElementTree

from shapely.geometry import Polygon

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL/'scripts'))
from aesthetic_system import contrast_ratio
from export_north_arrows import svg
from landscape_cli import call_tool
from north_arrow import PRESETS, audit_board_symbol, board_symbol, build_symbol, direction, preset_info, symbol_colors
from prepare_print_board import apply_style_recipe, bind_board_case, compose, named_recipe, read
from select_landscape_style import build_replication_recipe, load_profiles
from style_asset_cases import select_case


TRANSFORM = [[2, 0, 173], [0, -2, 399]]
SOURCE = '北向旋转校验样例'


class NorthArrowTests(unittest.TestCase):
    def test_style_inventory_and_selection(self):
        catalog = call_tool('landscape_list_styles', {})
        self.assertEqual(len(set(PRESETS.values())), 13)
        for key in ('styles', 'style_families'):
            self.assertEqual({row['id']: row['north_arrow'] for row in catalog[key]},
                             {style: preset_info(style) for style in PRESETS})
        selected = call_tool('landscape_select_style', {'query': '图4第1列', 'compact': True})
        self.assertEqual(selected['north_arrow'], preset_info('warm-canopy-court'))

    def test_all_styles_follow_case_and_print_palette(self):
        brief = read(SKILL/'references/xincheng-print.json')
        for style in PRESETS:
            recipe = named_recipe(None, style)
            for scale in (150, 450, 750, 1500):
                with self.subTest(style=style, scale=scale):
                    cfg, summary = apply_style_recipe(dict(brief, scale=scale), recipe)
                    bind_board_case(cfg, None, summary)
                    cfg['north_arrow'] = dict(source=SOURCE, clockwise_deg=0)
                    group, info = board_symbol(cfg, TRANSFORM)
                    self.assertEqual(summary['asset_case'], select_case(style, scale)['case'])
                    self.assertEqual(recipe['north_arrow'], summary['north_arrow'])
                    self.assertEqual(summary['north_arrow'], preset_info(style))
                    self.assertEqual(info['style_id'], style)
                    self.assertEqual(group['name'], '指北针 · '+PRESETS[style])
                    colors = info['colors']
                    self.assertEqual(colors['paper'], cfg['solid'])
                    self.assertEqual(colors['ink'], cfg['paint']['ink'])
                    self.assertGreaterEqual(contrast_ratio(colors['ink'], cfg['solid']), 4.5)
                    self.assertGreaterEqual(min(contrast_ratio(colors[role], cfg['solid'])
                                                for role in ('muted', 'accent', 'leaf', 'water')), 3)
                    self.assertEqual(info['size_mm'], 16)

    def test_dual_axis_follows_render_medium(self):
        profiles = load_profiles(SKILL/'references/style-profiles.json')
        next(row for row in profiles['profiles'] if row['id']=='blue-lake-ripples')['axis']='site_domain'
        matches = [dict(id='blue-lake-ripples', score=10), dict(id='watercolor-depth', score=9)]
        recipe = build_replication_recipe(profiles, matches, [], [], None, None)
        self.assertEqual(recipe['axis_composition']['mode'], 'dual_axis')
        self.assertEqual(recipe['north_arrow'], preset_info('watercolor-depth'))
        cfg, summary = apply_style_recipe(read(SKILL/'references/xincheng-print.json'), recipe)
        bind_board_case(cfg, None, summary)
        cfg['north_arrow'] = dict(source=SOURCE, clockwise_deg=90)
        self.assertEqual(board_symbol(cfg, TRANSFORM)[1]['name'], '水彩笔锋')

    def test_locked_and_forbidden_colors(self):
        paint = dict(ink='293F38', accent='863411', accent_text='993D19', colors=dict(planting='EEEEEE', water='0022AA'),
                     forbidden_colors=['0022AA'], locked_roles=['accent', 'planting'])
        colors = symbol_colors('FFFFFF', paint)
        self.assertEqual(colors['accent'], paint['accent'])
        self.assertEqual(colors['leaf'], colors['ink'])
        self.assertNotIn('0022AA', colors.values())
        self.assertNotEqual(symbol_colors('FFFFFF', dict(forbidden_colors=['293F38']))['ink'], '293F38')
        self.assertGreaterEqual(contrast_ratio(symbol_colors('111111', {})['ink'], '111111'), 4.5)

    def test_cad_uses_linear_transform_only(self):
        for vector, expected in (([0, 1], 0), ([1, 0], 90), ([0, -1], 180), ([-1, 0], 270), ([1, -2], 153.434949)):
            self.assertAlmostEqual(direction(dict(cad_vector=vector, source=SOURCE), TRANSFORM), expected, places=5)
        self.assertEqual(direction(dict(cad_vector=[0, 1], source=SOURCE), [[0, 4, -50], [8, 0, 64]]), 90)
        self.assertAlmostEqual(direction(dict(cad_vector=[1, 1], source=SOURCE), [[1, 0], [0, -2]]), 26.565051, places=5)
        for degrees, expected in ((-90, 270), (360, 0), (720.5, .5)):
            self.assertEqual(direction(dict(clockwise_deg=degrees, source=SOURCE), None), expected)

    def test_invalid_direction_or_style_never_silently_defaults(self):
        for raw in (None, True, {}, dict(clockwise_deg=0, source=' '), dict(cad_vector=[0, 0]), dict(cad_vector=[1]),
                    dict(cad_vector=[1, math.inf]), dict(clockwise_deg=math.nan), dict(clockwise_deg=True),
                    dict(clockwise_deg=90, cad_vector=[1, 0]), dict(clockwise_deg=0, style_id='pale_editorial'),
                    dict(clockwise_deg=0, size_mm=11.99), dict(clockwise_deg=0, size_mm=16.51)):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                direction({'source': SOURCE, **raw} if isinstance(raw, dict) else raw, TRANSFORM)
        with self.assertRaises(ValueError):
            direction(dict(source=SOURCE, cad_vector=[1, 0]), None)
        with self.assertRaises(ValueError):
            preset_info('unregistered')

    def test_closed_vector_parts_upright_label_and_rotated_bearing(self):
        colors = symbol_colors('FFFFFF', {})
        for style in PRESETS:
            for angle in (0, 30, 45, 90, 113.869915, 180, 270, 315):
                with self.subTest(style=style, angle=angle):
                    group = build_symbol(style, colors, [120, 120], 240, angle)
                    parts = {layer['name']: layer['loops'] for layer in group['children']}
                    self.assertEqual(len(parts), len(group['children']))
                    tip = parts['针尖'][0][0]
                    letter = parts.pop('北向 N')[0]
                    self.assertEqual(letter[0][0], letter[1][0])
                    self.assertLess(letter[1][1], letter[0][1])
                    for point in (tip, [letter[0][0]+10, letter[0][1]-13]):
                        bearing = math.degrees(math.atan2(point[0]-120, 120-point[1]))
                        self.assertAlmostEqual(math.remainder(bearing-angle, 360), 0, places=4)
                    label = Polygon(letter)
                    self.assertTrue(label.is_valid)
                    for loops in parts.values():
                        for ring in loops:
                            shape = Polygon(ring)
                            self.assertTrue(shape.is_valid and shape.area > 0)
                            self.assertGreater(shape.distance(label), 1)
                    if style == 'woodland-pond':
                        for arc in parts['等高弧']:
                            self.assertGreater(Polygon(arc).distance(Polygon(parts['针尖'][0])), 3)
                    xml = ElementTree.fromstring(svg(group))
                    self.assertEqual(xml.attrib['width'], '16mm')
                    self.assertEqual(len(xml.findall('{*}path')), len(group['children']))

    def test_print_layout_has_either_one_arrow_or_original_cad_axes(self):
        cfg = dict(solid='FFFFFF', title='校样', sheet_title='景观总平面图', date='2026.12', sheet_code='LP-01',
                   scale=750, dpi=300, context='示意', training=dict(profile='warm-canopy-court', surfaces=[]),
                   map_frame=[132, 345, 4829, 2908], insets=[], legend=[])
        axes = {'X', 'Y', 'CAD'}
        for size in (None, False, 12, 16, 16.5):
            spec = dict(source=SOURCE, size_mm=size, cad_vector=[1, -2]) if size else size
            job = compose(dict(size=[4961, 3508]), dict(cfg, north_arrow=spec), {}, [], {},
                          lambda point: point, Path('.'), cad_matrix=TRANSFORM)
            groups = [layer for layer in job['layers'] if layer['name'].startswith('指北针 · ')]
            boxes = {item['text']: () for item in job['texts']}
            if size:
                self.assertFalse(axes.intersection(boxes))
                self.assertEqual(len(groups), 1)
                self.assertEqual(job['north_arrow']['size_mm'], size)
                points = groups[0]['children'][0]['loops'][0]
                self.assertGreater(min(point[1] for point in points), 24)
                self.assertLess(max(point[1] for point in points), 276)
            else:
                self.assertFalse(groups)
                self.assertTrue(axes.issubset(boxes))
                result = audit_board_symbol([], job, job, boxes)
                self.assertEqual(result['status'], 'cad_axes')
                with self.assertRaises(ValueError):
                    audit_board_symbol([], job, job, {})

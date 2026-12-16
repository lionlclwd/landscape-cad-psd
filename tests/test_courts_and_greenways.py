import hashlib
import json
import sys
import unittest
from pathlib import Path

import ezdxf

SKILL = Path(__file__).resolve().parents[1]
ROOT = SKILL.parent
sys.path.insert(0, str(SKILL / 'scripts'))

from board_style import (
    build_union_track_edging_loops,
    color_geometry,
    paint_settings,
    resolve_court_palette,
    resolve_track_palette,
)
from activity_palettes import activity_catalog, activity_default
from prepare_print_board import GROUP, compose, composite_region
from recognize_sports_courts import recognize


class CourtsAndGreenwaysTests(unittest.TestCase):
    def test_activity_palettes_follow_all_styles_and_render_independent_faces(self):
        profiles = json.loads((SKILL / 'references/style-profiles.json').read_text('utf-8'))['profiles']
        catalog = activity_catalog()
        self.assertEqual({activity_default(row['id']) for row in profiles}, set(catalog['presets']))
        from copy import deepcopy
        from prepare_print_board import apply_style_recipe, named_recipe

        def face(name, bounds, *holes, **attrs):
            x, y, right, bottom = bounds
            return dict(name=name, color='BBBBBB',
                        loops=[[(x, y), (right, y), (right, bottom), (x, bottom)], *holes], **attrs)

        base = json.loads((SKILL / 'references/xincheng-print.json').read_text('utf-8'))
        base.update(map_frame=[0, 0, 280, 160], insets=[], labels=[], legend=[
            {'label': '儿童活动区', 'color': 'BBBBBB'}, {'label': '运动活动区', 'color': 'BBBBBB'},
        ])
        base.pop('court_occurrences', None)
        source = {
            'paving': [face('10 SOLID', (20, 20, 120, 130), source_layer='运动活动区'),
                       face('11 运动活动区外圈', (20, 110, 120, 130)),
                       face('12 运动活动区跳色', (65, 45, 80, 65))],
            'extra': [face('20 儿童活动区', (145, 20, 260, 130),
                           [(155, 40), (175, 40), (175, 60), (155, 60)]),
                      face('21 儿童活动区图案', (205, 45, 230, 70)),
                      face('22 儿童活动区设备投影', (210, 100, 230, 110))],
            'court_base': [face('30 篮球场', (25, 35, 57, 66), sport='basketball')],
            'court_lines': [face('30 篮球标线', (25, 40, 57, 42))],
        }
        for profile in profiles:
            with self.subTest(style=profile['id']):
                cfg, _ = apply_style_recipe(deepcopy(base), named_recipe(None, profile['id']))
                geom = deepcopy(source)
                color_geometry(cfg, geom, {})
                applied = cfg['paint']['activity_palettes']
                expected = catalog['presets'][activity_default(profile['id'])]
                self.assertEqual(applied['sports']['used_roles'], {'primary': 1, 'secondary': 1, 'accent': 1})
                self.assertEqual(applied['playground']['used_roles'], {'primary': 1, 'accent': 1})
                self.assertEqual(geom['extra'][0]['name'], source['extra'][2]['name'])
                self.assertEqual(geom['court_lines'][0]['color'], 'FFFFFF')
                self.assertEqual(cfg['legend'][0]['color'], expected['playground']['primary'])
                job = {'size': [280, 160], 'caption': 'Test'}
                compose(job, cfg, geom, [], {}, lambda p: p, Path('.'))
                output = composite_region(job['layers'], (0, 0, 280, 160), 1).convert('RGB')
                self.assertEqual(output.getpixel((91, 75)), tuple(bytes.fromhex(expected['sports']['primary'])))
                self.assertEqual(output.getpixel((70, 55)), tuple(bytes.fromhex(expected['sports']['accent'])))
                self.assertEqual(output.getpixel((220, 55)), tuple(bytes.fromhex(expected['playground']['accent'])))
                self.assertEqual(output.getpixel((97, 119)), tuple(bytes.fromhex(expected['sports']['secondary'])))
                self.assertEqual(output.getpixel((162, 49)), tuple(bytes.fromhex(cfg['solid'])))
                self.assertEqual(output.getpixel((37, 41)), (255, 255, 255))

        base['presentation']['activity_palettes'] = {'sports': 'night-amber', 'playground': 'off'}
        geom = deepcopy(source)
        color_geometry(base, geom, {})
        self.assertEqual(base['paint']['activity_palettes']['sports']['preset'], 'night-amber')
        self.assertTrue(all(face['activity_kind'] == 'sports' for face in geom['activities']))
        self.assertEqual(len(geom['extra']), 3)

    def test_catalog_hashes_files_and_style_ids_are_valid(self):
        ref_path = SKILL / 'references' / 'courts-and-greenways.json'
        self.assertTrue(ref_path.is_file())
        data = json.loads(ref_path.read_text('utf-8'))

        profiles = json.loads((SKILL / 'references' / 'style-profiles.json').read_text('utf-8'))
        valid_styles = {p['id'] for p in profiles['profiles']}
        self.assertEqual(len(data['sports_courts']), 8)
        self.assertEqual(len(data['greenways_and_jogging_tracks']), 5)
        self.assertEqual(len(data['reference_images']), 55)

        for entry in data['sports_courts'].values():
            for preset in entry['presets'].values():
                for sid in preset['recommended_styles']:
                    self.assertIn(sid, valid_styles, f'Invalid court style ID: {sid}')

        for entry in data['greenways_and_jogging_tracks'].values():
            for variant in entry['variants'].values():
                for sid in variant['recommended_styles']:
                    self.assertIn(sid, valid_styles, f'Invalid track style ID: {sid}')

    def test_archive_image_hashes_when_available(self):
        data = json.loads((SKILL / 'references/courts-and-greenways.json').read_text('utf-8'))
        if not (ROOT / data['archive_catalog']).is_file():
            self.skipTest('Requires the optional image archive')
        self.assertTrue((ROOT / data['archive_dir'] / '总览分类图板-球场固定配色.jpg').is_file())
        self.assertTrue((ROOT / data['archive_dir'] / '总览分类图板-绿道慢跑道白色收边.jpg').is_file())
        for item in data['reference_images']:
            img_path = ROOT / item['image_file']
            self.assertTrue(img_path.is_file(), f'Missing reference image: {img_path}')
            digest = hashlib.sha256(img_path.read_bytes()).hexdigest()
            self.assertEqual(digest, item['image_sha256'], f'Hash mismatch for {item["id"]}')

    def test_palette_resolution_avoids_substring_collision(self):
        tt = resolve_court_palette('table_tennis')
        self.assertEqual(tt['sport'], 'table_tennis')
        self.assertEqual(tt['accent_zone'], '4872A1')
        self.assertEqual(resolve_court_palette('乒乓球场')['sport'], 'table_tennis')
        self.assertEqual(resolve_court_palette('tennis')['sport'], 'tennis')
        self.assertEqual(resolve_court_palette('门球场')['sport'], 'gateball')

        for query, expected_family in [
            ('蓝色跑道', 'blue_track'),
            ('紫色跑道', 'purple_track'),
            ('红色跑道', 'red_track'),
            ('灰色跑道', 'gray_track'),
            ('双色分流', 'dual_lane_track'),
        ]:
            info = resolve_track_palette(query, scale=1000)
            self.assertEqual(info['family'], expected_family)
            self.assertTrue(info['white_edging']['required'])
            self.assertEqual(info['white_edging']['side_edge_color'], 'FFFFFF')
            self.assertAlmostEqual(info['white_edging']['resolved_plan_width_m'], 0.24)

    def test_unioned_track_edging_eliminates_internal_seam_and_renders_above_surface(self):
        # Two touching CAD track segments spanning x=[20, 120] and x=[120, 220], y=[40, 80]
        # At 300 dpi and 1:1000 scale, sheet px_per_m = 11.811 px/m -> width 40px (~3.39m).
        seg_a = [[(20, 40), (120, 40), (120, 80), (20, 80)]]
        seg_b = [[(120, 40), (220, 40), (220, 80), (120, 80)]]
        cfg = {
            'dpi': 300,
            'scale': 1000,
            'source_px_per_m': 8,
            'solid': 'F5F3EC',
            'sites': 'EBECE5',
            'planting': '6E8A67',
            'title': '测试',
            'sheet_title': '总平',
            'date': '2026-12-11',
            'sheet_code': 'L-01',
            'context': '测试说明',
            'map_frame': [0, 0, 260, 140],
            'insets': [],
            'legend': [],
            'presentation': {
                'track_style': {'family': 'purple_track', 'variant': 'paris_lavender'},
                'court_palettes': {'badminton': 'green_terracotta_apron'},
            },
            'court_occurrences': [
                {'insert': 'C1', 'frame': 'E1', 'sport': '羽毛球', 'surface_color': '548A78', 'line_color': 'FFFFFF'},
            ],
            'training': {
                'surfaces': [
                    {'name': '环路慢行色带', 'groups': ['paving'], 'ids': ['T1', 'T2'], 'palette_role': 'track', 'tone': 'BD9175'},
                    {'name': '球场细颗粒', 'groups': ['court_base'], 'ids': ['C1'], 'palette_role': 'court', 'tone': '568B79'},
                ],
            },
        }
        geom = {
            'paving': [
                {'name': 'T1 碎沙', 'color': 'BD9175', 'loops': seg_a},
                {'name': 'T2 碎沙', 'color': 'BD9175', 'loops': seg_b},
            ],
            'extra': [
                {'name': 'E1 羽毛球活动区', 'color': '86998B', 'loops': [[(20, 95), (90, 95), (90, 130), (20, 130)]]},
            ],
            'court_base': [
                {'name': 'C1 羽毛球塑胶面', 'color': '548A78', 'loops': [[(30, 102), (80, 102), (80, 123), (30, 123)]]},
            ],
            'court_lines': [
                {'name': 'C1 羽毛球标线', 'color': 'FFFFFF', 'loops': [[(30, 112), (80, 112), (80, 113), (30, 113)]]},
            ],
        }
        paint_settings(cfg, {})
        self.assertEqual(cfg['court_occurrences'][0]['surface_color'], '528B77')
        self.assertEqual(cfg['court_occurrences'][0]['outer_apron_color'], 'A9655E')
        self.assertTrue(cfg['training']['surfaces'][1].get('use_face_tone'))
        self.assertEqual(cfg['training']['surfaces'][0]['tone'], '8B7FA8')

        color_geometry(cfg, geom, {})
        self.assertEqual(geom['paving'][0]['color'], '8B7FA8')
        self.assertEqual(geom['extra'][0]['color'], 'A9655E')
        self.assertEqual(geom['court_base'][0]['color'], '528B77')
        self.assertEqual(len(geom.get('track_edging', [])), 1)
        self.assertEqual(geom['track_edging'][0]['color'], 'FFFFFF')

        # Render via compose() + composite_region() and inspect real pixel colors.
        job = {'size': [260, 140], 'caption': 'test'}
        compose(job, cfg, geom, [], {}, lambda p: p, Path('.'))
        layer_names = [g['name'] for g in job['layers']]
        self.assertIn(GROUP['track_edging'], layer_names)
        self.assertGreater(layer_names.index(GROUP['track_edging']), layer_names.index(GROUP['paving']))
        self.assertLess(layer_names.index(GROUP['track_edging']), layer_names.index(GROUP['court_lines']))

        img = composite_region(job['layers'], (0, 0, 260, 140), 1).convert('RGB')
        # Top white edge stripe inside track (y=40 + ~2px inset = 42) must be pure white.
        self.assertEqual(img.getpixel((120, 42)), (255, 255, 255))
        # Center of shared seam between T1 and T2 (x=120, y=60) must stay purple track, NOT a white cross-bar.
        self.assertEqual(img.getpixel((120, 60)), (0x8B, 0x7F, 0xA8))
        # Badminton outer apron and inner court must both match fixed palette.
        self.assertEqual(img.getpixel((25, 110)), (0xA9, 0x65, 0x5E))
        self.assertEqual(img.getpixel((55, 106)), (0x52, 0x8B, 0x77))

        # Sanity-check union helper directly on disjoint loops with a tiny 0.2px seam.
        edging = resolve_track_palette('blue_track', scale=1000)['white_edging']
        rings = build_union_track_edging_loops(
            [[[(0, 0), (100, 0), (100, 40), (0, 40)]], [[(100.2, 0), (200, 0), (200, 40), (100.2, 40)]]],
            11.811,
            edging,
        )
        self.assertEqual(len(rings), 2)
        # Narrow zebra-crossing bars (~0.4m wide = ~4.7px) must not be filled solid white.
        zebra_rings = build_union_track_edging_loops(
            [[[(0, 0), (40, 0), (40, 4.7), (0, 4.7)]]],
            11.811,
            edging,
        )
        self.assertEqual(zebra_rings, [])

    def test_recognize_gateball_and_table_tennis_with_recommended_palettes(self):
        doc = ezdxf.new('R2010')
        doc.units = 6
        ms = doc.modelspace()

        # 1) Gateball court 20m x 15m with 1.0m outer restriction band.
        ms.add_lwpolyline([(0, 0), (20, 0), (20, 15), (0, 15)], close=True)
        ms.add_lwpolyline([(-1, -1), (21, -1), (21, 16), (-1, 16)], close=True)

        # 2) Table tennis table 2.74m x 1.525m with center net line + doubles line.
        ms.add_lwpolyline([(30, 0), (32.74, 0), (32.74, 1.525), (30, 1.525)], close=True)
        ms.add_line((31.37, 0), (31.37, 1.525))
        ms.add_line((30, 0.7625), (32.74, 0.7625))

        # 3) Table tennis table with net line + nearby label.
        ms.add_lwpolyline([(36, 0), (38.74, 0), (38.74, 1.525), (36, 1.525)], close=True)
        ms.add_line((37.37, 0), (37.37, 1.525))
        ms.add_text('乒乓球场', dxfattribs={'insert': (37.3, 3.0)})

        # 4) Distractor rectangle of same size without net line or label must NOT confirm.
        ms.add_lwpolyline([(45, 0), (47.74, 0), (47.74, 1.525), (45, 1.525)], close=True)

        report = recognize(doc)
        types = sorted(c['type'] for c in report['courts'])
        self.assertEqual(types, ['gateball', 'table_tennis', 'table_tennis'])

        gb = next(c for c in report['courts'] if c['type'] == 'gateball')
        self.assertEqual(gb['recommended_palette']['sport'], 'gateball')
        self.assertEqual(gb['recommended_palette']['default_preset'], 'turf_green_red_border')
        self.assertEqual(gb['recommended_palette']['plan_harmonized_hex']['inner_court'], '5C8E62')
        self.assertEqual(gb['recommended_palette']['plan_harmonized_hex']['outer_apron'], 'B0685A')

        tt = next(c for c in report['courts'] if c['type'] == 'table_tennis')
        self.assertEqual(tt['recommended_palette']['sport'], 'table_tennis')
        self.assertEqual(tt['recommended_palette']['default_preset'], 'red_pu_blue_tables')
        self.assertEqual(tt['recommended_palette']['plan_harmonized_hex']['accent_zone'], '4872A1')


    def test_auto_defaults_activate_across_all_styles_and_sync_legend(self):
        from copy import deepcopy
        from prepare_print_board import apply_style_recipe, named_recipe

        brief_path = SKILL / 'references' / 'xincheng-print.json'
        base_cfg = json.loads(brief_path.read_text('utf-8'))
        profiles = json.loads((SKILL / 'references' / 'style-profiles.json').read_text('utf-8'))['profiles']
        self.assertEqual(len(profiles), 13)

        for prof in profiles:
            sid = prof['id']
            with self.subTest(style=sid):
                recipe = named_recipe(brief_path, sid)
                styled, _ = apply_style_recipe(deepcopy(base_cfg), recipe)
                paint = styled['paint']
                self.assertIsNotNone(paint['track_style'])
                self.assertTrue(paint['track_style']['white_edging']['required'])
                self.assertNotEqual(paint['colors']['track'], paint['colors']['stone'])
                self.assertIn('badminton', paint['court_palettes'])
                expected_inner = paint['court_palettes']['badminton']['inner_court']
                expected_outer = paint['court_palettes']['badminton']['outer_apron']
                expected_track = paint['track_style']['surface_hex']

                geom = {
                    'paving': [
                        {'name': '81910 碎沙', 'color': 'BD9175', 'loops': [[(20, 40), (200, 40), (200, 80), (20, 80)]]},
                    ],
                    'extra': [
                        {'name': '942BA 羽毛球活动区', 'color': 'B7B8B1', 'loops': [[(20, 100), (140, 100), (140, 180), (20, 180)]]},
                    ],
                    'court_base': [
                        {'name': '942B0 羽毛球塑胶面', 'color': '548A78', 'loops': [[(40, 115), (120, 115), (120, 165), (40, 165)]]},
                    ],
                    'court_lines': [
                        {'name': '942B0 羽毛球标线', 'color': 'FFFFFF', 'loops': [[(40, 115), (120, 115), (120, 117), (40, 117)]]},
                    ],
                }
                color_geometry(styled, geom, {})
                self.assertEqual(geom['paving'][0]['color'], expected_track)
                self.assertEqual(geom['extra'][0]['color'], expected_outer)
                self.assertEqual(geom['court_base'][0]['color'], expected_inner)
                self.assertEqual(len(geom.get('track_edging', [])), 1)
                self.assertEqual(geom['track_edging'][0]['color'], 'FFFFFF')
                legend_by_label = {e['label']: e.get('color') for e in styled['legend']}
                self.assertEqual(legend_by_label['慢行环路'], expected_track)
                self.assertEqual(legend_by_label['羽毛球场'], expected_inner)

    def test_explicit_disable_and_generic_named_track_detection(self):
        cfg_off = {
            'solid': 'F4F4F0', 'sites': 'A8B986', 'planting': '6B8252',
            'dpi': 300, 'scale': 1000,
            'presentation': {'track_style': 'off', 'court_palettes': 'off'},
            'training': {'surfaces': [
                {'name': '环路慢行色带', 'groups': ['paving'], 'ids': ['T1'], 'palette_role': 'track', 'tone': 'BD9175'},
            ]},
            'court_occurrences': [{'insert': 'C1', 'frame': 'F1', 'sport': '羽毛球', 'surface_color': '548A78'}],
            'legend': [],
        }
        paint_settings(cfg_off, {})
        self.assertIsNone(cfg_off.get('paint'))

        # Generic CAD drawing with no palette_role='track' rule, only a named paving polygon.
        cfg_generic = {
            'solid': 'F4F4F0', 'sites': 'A8B986', 'planting': '6B8252',
            'dpi': 300, 'scale': 1000,
            'training': {'surfaces': []},
            'legend': [],
        }
        geom_generic = {
            'paving': [{'name': 'P1 彩色健身步道', 'color': 'D0C8B8', 'loops': [[(10, 10), (210, 10), (210, 50), (10, 50)]]}],
        }
        color_geometry(cfg_generic, geom_generic, {})
        self.assertEqual(geom_generic['paving'][0]['color'], '5A8FB3')
        self.assertEqual(len(geom_generic.get('track_edging', [])), 1)
        self.assertEqual(geom_generic['track_edging'][0]['color'], 'FFFFFF')


if __name__ == '__main__':
    unittest.main()

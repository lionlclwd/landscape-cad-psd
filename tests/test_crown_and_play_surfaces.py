import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from activity_palettes import play_surface
from board_style import color_geometry
from crown_sources import bind_source_effect, crown_effects
from inspect_psd import layer_role
from play_surfaces import play_texture_layers
from prepare_cad_plan import bind_play_labels
from style_asset_cases import RULES, apply_case, load, select_case
from trained_plan_assets import bind_crowns, resolve_bundled_library


class PresetEffects(unittest.TestCase):
    def test_every_registered_crown_including_rebinding_and_large_canopies(self):
        observed = {}
        tree = dict(handle='A1', center=[500, 500], r=360)
        for style in load(RULES)['profiles']:
            selection = select_case(style, 300)
            spec = dict(surfaces=[], large_at_px=220)
            apply_case(spec, selection)
            library = resolve_bundled_library(spec, selection['allowed'])
            for key, source in library['crowns'].items():
                tree['style_asset_id'] = key
                bind_crowns([tree], {'training': spec}, library, Path('.'))
                observed[key] = tree['shadow_mode']
                self.assertEqual(tree['source_layer_id'], crown_effects()[key]['layer_id'])
                shadow = source['source_shadow']
                if not shadow:
                    self.assertNotIn('native_shadow', tree)
                    continue
                fx = tree['native_shadow']
                scale = tree['diameter'] / max(source['size_px'])
                self.assertTrue(fx['useGlobalLight'])
                self.assertEqual(fx['angle'], shadow['angle'])
                self.assertEqual(fx['choke']['value'], shadow['choke'])
                self.assertAlmostEqual(fx['distance']['value'], shadow['distance'] * scale, places=3)
                self.assertAlmostEqual(fx['size']['value'], min(250, shadow['size'] * scale), places=3)
                spec['custom_shadow'] = {'opacity': .25, 'blur_px': 6}
                bind_crowns([tree], {'training': spec}, library, Path('.'))
                self.assertEqual(tree['native_shadow']['size']['value'], 6)
                self.assertEqual(tree['native_shadow']['opacity'], .25)
                del spec['custom_shadow']
        self.assertEqual(set(observed), set(crown_effects()))
        self.assertEqual(list(observed.values()).count('native_fx'), 41)
        self.assertEqual(list(observed.values()).count('source_pixels'), 8)

    def test_wrong_column_and_crop_are_rejected(self):
        selection = select_case('round-canopy-garden', 300)
        spec = dict(surfaces=[])
        apply_case(spec, selection)
        row = next(iter(resolve_bundled_library(spec, [])['crowns'].values()))
        with self.assertRaises(ValueError):
            bind_source_effect(row, 'native/night')
        for change in (dict(bbox_px=[0, 0, 4, 4]), dict(png_sha256='wrong'), dict(source_shadow=None)):
            with self.assertRaises(ValueError):
                bind_source_effect(dict(row, **change), selection['id'])


class PlayAreas(unittest.TestCase):
    def test_specific_source_labels(self):
        for name, kind in [('儿童戏水池', 'wading_pool'), ('paddling_pool', 'wading_pool'),
                           ('游戏沙坑', 'sandpit'), ('戏沙区', 'sandpit'), ('splash pad', 'splash_pad')]:
            self.assertEqual(play_surface(name), kind)
            self.assertEqual(layer_role({'path': [name, 'Layer 12']}), (kind, 'parent_group'))
        for name in ('跳远沙坑', '消防水池', '沉砂池', '戏水池池壁', '沙坑设备', '高尔夫沙坑', '沙坑及戏水池'):
            self.assertIsNone(play_surface(name))

    def test_labels_inside_holes_and_overlaps(self):
        outer = [(0, 0), (80, 0), (80, 80), (0, 80)]
        hole = [(20, 20), (40, 20), (40, 40), (20, 40)]
        item = dict(handle='A', group='paving', source_layer='PAVING', loops=[outer, hole])
        bind_play_labels([item, dict(item, handle='B')], [('沙坑', (10, 10))])
        bind_play_labels([item], [('沙坑', (30, 30))])
        bind_play_labels([item], [('沙坑', (20, 30))])
        bind_play_labels([item], [('沙坑', (0, 10))])
        bind_play_labels([item], [('沙坑', (10, 10)), ('儿童浅池', (15, 15))])
        self.assertNotIn('play_label', item)
        bind_play_labels([item], [('儿童戏水池', (10, 10))])
        self.assertEqual(item['play_label'], '儿童戏水池')

    def test_grain_respects_locked_colors_and_holes(self):
        def square(a, b):
            return [(a, a), (b, a), (b, b), (a, b)]
        geom = {'paving': [dict(name='A 游戏沙坑', loops=[square(0, 80), square(20, 30)]),
                           dict(name='B 儿童戏水池', loops=[square(40, 60)])]}
        color_geometry({'object_colors': {'B': '#123abc'}}, geom, {})
        self.assertEqual(geom['activities'][1]['color'], '123ABC')
        with tempfile.TemporaryDirectory() as folder:
            layer, = play_texture_layers(geom, 30, Path(folder))
            with Image.open(layer['file']) as pixels:
                alpha = pixels.getchannel('A')
                for xy in (25, 50):
                    self.assertEqual(alpha.getpixel((xy-layer['left'], xy-layer['top'])), 0)
                self.assertGreater(alpha.getextrema()[1], 0)

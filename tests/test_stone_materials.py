import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageChops
from shapely import union_all
from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from stone_materials import CATALOG, bind_paving, lookup
from stone_template import check_bindings, grey_stagger_layout
from trained_plan_assets import material_pixels, material_tasks, material_worker


def job(choice):
    return dict(stone_paving=dict(query=choice['asset'], asset_key=choice['asset_key'],
                                  display_repeat_m=1, texture_anchor_px=[8, 3]),
                dpi=254, scale=100, training=dict(surfaces=[
                    dict(name='广场', groups=['paving'], role='stone_paving', case_role='PAVE-general', tone='123456'),
                    dict(name='入口', groups=['hardscape_paving'], role='stone_paving', asset='PARK-PLAZA'),
                    dict(name='草坪', groups=['fields'], palette_role='lawn', asset='LAWN'),
                ]))


class NativeStoneTests(unittest.TestCase):
    def test_keywords_and_missing_materials(self):
        for text, expected in [('现代产业园浅灰花岗石', 'MAT-0487'), ('商业街区花岗岩', 'MAT-0488'),
                               ('产业园深灰花岗岩', 'MAT-0493'), ('石灰石错缝', 'MAT-0496'),
                               ('黄砂岩', 'MAT-0492'), ('火山岩人字拼', 'MAT-0504')]:
            self.assertEqual(lookup(text)['asset'], expected)
        for text in ('不要花岗岩', '青石板', '玄武岩', 'MAT-0149', '深灰花岗岩纯石纹', '砂岩和花岗岩', '灰条错缝'):
            self.assertEqual(lookup(text)['status'], 'review')

    def test_lock_and_prevent_double_joints(self):
        config = job(lookup('深灰方板'))
        with self.assertRaisesRegex(ValueError, '带缝'):
            bind_paving(config)
        config['stone_paving']['pattern_preview'] = True
        config['stone_paving']['asset_key'] = 'stale'
        with self.assertRaisesRegex(ValueError, '锁定'):
            bind_paving(config)
        with self.assertRaises(ValueError):
            check_bindings(['入口', '广场'], {'入口': 'a', '广场': 'b'})
        with self.assertRaises(ValueError):
            check_bindings(['入口', '广场'], {'入口': 'a'})

    def test_all_maps_render_and_clip(self):
        catalog = json.loads(CATALOG.read_bytes())
        rows = [row for row in catalog['materials'] if row.get('stone')]
        self.assertGreaterEqual(len(rows), 20)
        self.assertEqual(len(rows), len({row['sha256'] for row in rows}))
        face = dict(name='广场', loops=[list(box(0, 0, 173, 128).exterior.coords), list(box(32, 22, 48, 37).exterior.coords)])
        with tempfile.TemporaryDirectory() as directory:
            for row in rows:
                with self.subTest(asset=row['id']):
                    choice = lookup(row['id'])
                    config = job(choice)
                    config['stone_paving']['pattern_preview'] = choice['joints']
                    bind_paving(config)
                    first, second, grass = config['training']['surfaces']
                    self.assertEqual(first['asset'], second['asset'])
                    self.assertEqual(grass['asset'], 'LAWN')
                    self.assertNotIn('case_role', first)
                    library = dict(materials={row['id']: dict(row, path=choice['path'])})
                    tasks = material_tasks(config, {'paving': [face]}, library, Path(directory))
                    layer = material_worker(tasks['广场'])
                    with Image.open(layer['file']) as rendered:
                        self.assertEqual(rendered.getpixel((40, 30))[3], 0)
                        self.assertEqual(rendered.getpixel((8, 3))[3], 255)
                        self.assertEqual(rendered.getpixel((8, 3)), rendered.getpixel((108, 103)))
                        overlap = dict(loops=[list(box(83, 8, 155, 88).exterior.coords)])
                        other, bounds = material_pixels(choice['path'], second, [overlap], [], 100)
                        difference = ImageChops.difference(rendered.crop(bounds).convert('RGB'), other.convert('RGB'))
                        self.assertIsNone(difference.getbbox())

    def test_opt_in_stripe_covers_multipart_surface(self):
        surface = union_all([box(0, 0, 24, 6), box(24, 10, 28, 15)])
        parts = grey_stagger_layout(surface, (0, 0), width=.4, step=.6)
        self.assertAlmostEqual(union_all(parts).symmetric_difference(surface).area, 0)

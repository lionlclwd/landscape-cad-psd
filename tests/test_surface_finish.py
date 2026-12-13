import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL/'scripts'))
from export_surface_finishes import BRIEF, SIZE, measurements, sample_library, sample_pair, scene
from landscape_cli import call_tool
from prepare_print_board import apply_style_recipe, named_recipe, read, rectangle
from site_light import effect_domains, mask_for
from style_asset_cases import select_case
from surface_finish import build_finishes, configure_finish, relief
from surface_profiles import FINISHES, finish_info


@unittest.skipUnless((SKILL.parent / '分析成果/材质库/materials.json').is_file(), "Requires the optional project reference assets")
class SurfaceFinishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.library = sample_library()
        cls.brief = read(BRIEF)

    def test_four_scales_match_style_palette_and_grain(self):
        inventory = call_tool('landscape_list_styles', {})['styles']
        self.assertEqual({row['id']: row['surface_finish'] for row in inventory},
                         {key: finish_info(key) for key in FINISHES})
        profiles = read(SKILL/'references/style-profiles.json')['profiles']
        quiet_water={'watercolor-depth','soft-canopy','muted-green-ivory','light-leaf-border','fine-leaf-lawn','warm-canopy-court','round-canopy-minimal'}
        source_spans={'watercolor-depth':(36,0),'soft-canopy':(31,0),'muted-green-ivory':(0,0),'olive-courtyard':(19,11),'woodland-pond':(14,18),
                      'light-leaf-border':(23,0),'round-canopy-garden':(9,20),'fine-leaf-lawn':(14,0),'warm-canopy-court':(21,0),'blue-lake-ripples':(41,10),
                      'round-canopy-minimal':(22,0),'luminous-nightscape':(4,6),'cloudwater-park':(22,38)}
        for scale in (150, 450, 750, 1500):
            metrics = {}
            combinations=set()
            for profile in profiles:
                style = profile['id']
                with self.subTest(style=style, scale=scale):
                    cfg, summary = apply_style_recipe(dict(self.brief, scale=scale), named_recipe(None, style))
                    preview = sample_pair(cfg, summary, self.library, SIZE)
                    combinations.add(hashlib.sha256(preview.tobytes()).hexdigest())
                    finish = cfg['surface_finish']
                    self.assertEqual(finish['case_id'], select_case(style, scale)['id'])
                    self.assertEqual(summary['surface_finish'], finish_info(style))
                    for domain, key in [('lawn', 'site_base_hex'), ('water', 'water_hex')]:
                        self.assertEqual(finish['targets'][domain], profile['render_preset'][key])
                    metrics[style] = measurements(preview, finish['targets'])
                    for domain,span in zip(('lawn','water'),source_spans[style],strict=True):
                        result=metrics[style][domain]
                        self.assertLessEqual(result['max_channel_error'], 6)
                        self.assertLess(result['delta_e76'], 3)
                        if (domain=='water' and style in quiet_water) or (domain=='lawn' and style=='muted-green-ivory'):
                            self.assertEqual(result['fine_contrast_rms'],0)
                            self.assertEqual(result['contrast_p90_p10'],0)
                        else:
                            self.assertGreater(result['fine_contrast_rms'], .5)
                            self.assertLess(result['fine_contrast_rms'], 16)
                            self.assertGreaterEqual(result['contrast_p90_p10'], 1)
                            self.assertAlmostEqual(result['contrast_p90_p10'],span,delta=4)
            self.assertEqual(len(combinations),13)
            self.assertGreater(metrics['blue-lake-ripples']['lawn']['fine_contrast_rms'],
                               2*metrics['round-canopy-minimal']['lawn']['fine_contrast_rms'])

    def test_surface_fields_are_registered_across_crops(self):
        for domain in ('lawn', 'water'):
            for profile in FINISHES:
                full = relief(profile, domain, (-241, 17, 347, 137), 15.748, 300, 0)
                crop = relief(profile, domain, (100, 70, 290, 115), 15.748, 300, 0)
                np.testing.assert_allclose(full[53:98, 341:531], crop, atol=1e-5)
                self.assertTrue(np.isfinite(full).all())

    def test_material_priority_beats_contour_extent_and_protects_holes(self):
        cfg, summary = apply_style_recipe(self.brief, named_recipe(None, 'blue-lake-ripples'))
        geom, _ = scene(cfg, summary, SIZE)
        cfg['presentation']['contour'] = '局部等高线'
        cfg['detail_linework'] = [dict(name='局部等高线', field_ids=['F01'])]
        cfg['training']['surfaces'][0]['ids'].append('F08')
        cfg['training']['surfaces'].append(dict(name='硬地', groups=['fields'], palette_role='stone', ids=['F08']))
        geom['fields'].append(rectangle('F08 石材', 135, 48, 20, 22, 'EEEEEE'))
        geom['fields'][0]['loops'] += rectangle('内孔', 20, 25, 30, 42, '000000')['loops']
        geom['paving'] = [rectangle('铺地', 70, 34, 39, 55, 'FFFFFF')]
        geom['site'] = [rectangle('项目红线', 0, 0, 520, SIZE[1], 'AAAAAA')]
        configure_finish(cfg, self.library)
        domains = effect_domains(cfg, geom)
        self.assertEqual([item['name'] for item in domains['lawn'][0]], ['F01 草坪'])
        with tempfile.TemporaryDirectory() as folder:
            rows = build_finishes(cfg, domains, Path(folder))
            self.assertEqual([row['domain'] for row in rows], ['lawn', 'water'])
            for item in rows:
                with Image.open(item['file']) as layer:
                    mask = Image.new('L', SIZE)
                    mask.paste(layer.getchannel('A'), (item['left'], item['top']))
                    expected = mask_for(*domains[item['domain']], cfg['map_frame'])
                    self.assertFalse(np.asarray(mask)[np.asarray(expected) == 0].any())
                    if item['domain'] == 'lawn':
                        for bounds in ((21, 26, 49, 65), (71, 35, 108, 87), (137, 50, 152, 69)):
                            self.assertIsNone(mask.crop(bounds).getbbox())
                    else:
                        self.assertIsNone(mask.crop((0, 0, 520, SIZE[1])).getbbox())

    def test_explicit_colors_and_project_supplied_textures_have_priority(self):
        cfg, summary = apply_style_recipe(self.brief, named_recipe(None, 'warm-canopy-court'))
        scene(cfg, summary, SIZE)
        cfg['paint']['colors'].update(water='305678', lawn='507138')
        cfg['paint']['locked_roles'] = ['water', 'site_base']
        finish = configure_finish(cfg, self.library)
        self.assertEqual(finish['targets']['lawn'], '507138')
        self.assertEqual(finish['targets']['water'], '305678')
        self.assertTrue(all(row['layer_opacity'] == 0 for row in finish['material_plates']))
        for source in ('reference_psd', 'plant_pack', 'style_specimen'):
            cfg['training']['asset_selection']['format'] = source
            self.assertIsNone(configure_finish(cfg, self.library))

    def test_lawn_and_waterless_board_creates_no_texture(self):
        cfg, summary = apply_style_recipe(self.brief, named_recipe(None, 'round-canopy-minimal'))
        scene(cfg, summary, SIZE)
        configure_finish(cfg, self.library)
        self.assertEqual(build_finishes(cfg, effect_domains(cfg, {}), Path('.')), [])

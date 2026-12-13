import io
import sys
import unittest
from pathlib import Path

import ezdxf
from ezdxf.lldxf.types import DXFTag

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import yuntu_preset as preset


@unittest.skipUnless((ROOT / 'assets/shimao-yuntu.zip').is_file(), "Requires the optional project reference assets")
class YuntuDraftingTests(unittest.TestCase):
    def test_sources_and_frame_coverage(self):
        records = preset.catalog()
        self.assertEqual(len(records), 96)
        self.assertEqual(sum(row['layouts'] for row in records.values()), 150)
        self.assertEqual(sum(len(row['frames']) for row in records.values()), 277)
        self.assertEqual(sum(row['views'] for row in records.values()), 664)
        self.assertEqual(sum(len(row['titles']) for row in records.values()), 601)
        self.assertEqual(set(records['YT03']['missing']), {'A1L', 'A2L'})
        self.assertEqual(len({records[key]['sha256'] for key in ('YT72', 'YT81', 'YT93')}), 3)
        unframed = []
        for key in records:
            record = preset.profile(key)
            for layout in record['layouts'][1:]:
                if not layout['frames']:
                    unframed.extend(key for view in layout['views'])
                    continue
                plans = [preset.sheet(record, item['handle']) for item in layout['frames']]
                for group in ('views', 'titles'):
                    self.assertCountEqual([item['handle'] for plan in plans for item in plan[group]],
                                          [item['handle'] for item in layout[group]], key)
        self.assertCountEqual(unframed, ['YT01', 'YT02', 'YT83', 'YT85'])

    def test_reopen_blank_title_and_full_size_viewports(self):
        doc = preset.template('YT16', '4F341')
        stream = io.StringIO()
        doc.write(stream)
        stream.seek(0)
        saved = ezdxf.read(stream)
        self.assertEqual(preset.check(saved, 'YT16', '4F341'), [])
        self.assertEqual((saved.units, saved.header['$TILEMODE'], len(saved.modelspace())), (4, 0, 0))
        page = saved.layout()
        self.assertEqual((page.dxf.paper_width, page.dxf.paper_height), (420, 297))
        self.assertEqual([round(1 / item.get_scale()) for item in page.query('VIEWPORT') if item.dxf.id > 1], [25, 10])
        titles = page.query('INSERT[name=="图名"]')
        self.assertEqual([ref.get_attrib_text('TITLE') for ref in titles], ['', ''])
        self.assertEqual([ref.get_attrib_text('SCALE') for ref in titles], ['1:25', '1:10'])
        fixed = {item.dxf.text for item in saved.blocks['XCA3'].query('TEXT')}
        self.assertEqual(fixed, {label['text'] for label in preset.profile('YT74')['labels']})
        self.assertFalse(saved.blocks['XCA3'].query('IMAGE INSERT ACAD_PROXY_ENTITY'))

    def test_corrupted_sheet_is_rejected(self):
        doc = preset.template('YT16', '4F341')
        page = doc.layout()
        page.main_viewport().dxf.layer = 'PUB_WINDW'
        page.query('VIEWPORT')[1].dxf.view_height = 0
        page.query('INSERT[name=="图名"]').first.get_attrib('TITLE').dxf.height = 2
        page.delete_entity(page.query('LWPOLYLINE').first)
        doc.layers.get('0-dim').dxf.color = 7
        page.dxf.paper_width = 594
        errors = preset.check(doc, 'YT16', '4F341')
        self.assertTrue({'views', 'marks', 'paper', 'borders', 'layers:0-dim', '主视口必须在 0 层'} <= set(errors), errors)

    def test_two_ratios_on_same_sheet_cannot_be_interchanged(self):
        doc = preset.template('YT16', '4F341')
        page = doc.layout()
        for factor in (25, 10):
            dimension = page.add_linear_dim((80, 248), (110, 210), (158, 210), dimstyle='daohe',
                                            override={'dimlfac': factor})
            dimension.render()
        page.query('DIMENSION')[1].dxf.text = '1200'
        issues = preset.check(doc, 'YT16', '4F341')
        self.assertEqual(len(issues), 2, issues)
        self.assertTrue(all(issue.startswith(page.query('DIMENSION')[1].dxf.handle) for issue in issues))

    def test_long_sheet_preserves_twist_freeze_and_view_state(self):
        plan = preset.sheet(preset.profile('YT09'), '480')
        self.assertEqual(plan['size'], (1261, 594))
        self.assertIn('BASE|0-hatch', plan['views'][0]['frozen'])
        doc = preset.template('YT09', '480')
        viewport = doc.layout().query('VIEWPORT')[1]
        self.assertAlmostEqual(viewport.dxf.view_twist_angle, 350.6712, places=4)
        self.assertIn('DIM_COOR', viewport.frozen_layers)
        viewport.dxf.status = -1
        self.assertEqual(preset.check(doc, 'YT09', '480'), [])
        viewport.dxf.status = 0
        self.assertIn('views', preset.check(doc, 'YT09', '480'))

    def test_rotated_and_specialty_frames(self):
        for key, handle, paper, rotation, count in [
            ('YT18', '478D7', (297, 420), 270, 4), ('YT78', '69BE', (307, 640), 270, 1),
            ('YT86', '8E4D8', (1061, 594), 0, 5), ('YT87', '3A950', (640, 297), 0, 2),
            ('YT88', 'D6BEE', (1271, 594), 0, 1), ('YT77', '8C3', (420, 297), 0, 0),
        ]:
            with self.subTest(key=key, handle=handle):
                doc = preset.template(key, handle)
                layout = doc.layout()
                self.assertEqual((layout.dxf.paper_width, layout.dxf.paper_height), paper)
                self.assertEqual(layout.query('INSERT').first.dxf.rotation, rotation)
                self.assertEqual(len(layout.query('VIEWPORT')) - 1, count)
                self.assertEqual(preset.check(doc, key, handle), [])

    def test_ambiguous_frame_and_missing_view_are_not_invented(self):
        record = preset.profile('YT09')
        with self.assertRaises(ValueError):
            preset.sheet(record, '4F341')
        layout = next(item for item in record['layouts'] if item['frames'])
        layout['views'].clear()
        with self.assertRaisesRegex(ValueError, '视口'):
            preset.sheet(record, '480')
        record['xref_id']['XCA1'] = None
        with self.assertRaisesRegex(ValueError, '同专业图框'):
            preset.sheet(record, '480')

    def test_sort_table_uses_copied_block_and_linetype_retains_font(self):
        doc = preset.template('YT77', '8C3')
        order = doc.objects.query('SORTENTSTABLE').first
        self.assertEqual(order.dxf.block_record_handle, doc.blocks['_ArchTick'].block_record_handle)
        order.dxf.block_record_handle = '0'
        self.assertTrue(any('顺序表' in issue for issue in preset.check(doc, 'YT77', '8C3')))
        doc = preset.template('YT87', '3A950')
        style = doc.styles.get('Standard')
        style.dxf.font = ''
        self.assertEqual(preset.check(doc, 'YT87', '3A950'), [])
        style.set_extended_font_data('SimHei')
        self.assertIn('linetypes:{ -e- }', preset.check(doc, 'YT87', '3A950'))

    def test_planting_linetype_shape_and_height(self):
        doc = preset.template('YT79', '3ABFF')
        tags = doc.linetypes.get('ZIGZAG').pattern_tags.tags
        shapes = [pos for pos, tag in enumerate(tags) if tag.code == 340]
        self.assertEqual([doc.entitydb[tags[pos].value].dxf.font.lower() for pos in shapes], ['ltypeshp.shx'] * 2)
        model = doc.modelspace()
        edge = model.add_lwpolyline([(0, 0, .25), (1000, 0, 0)], format='xyb',
                                    dxfattribs={'layer': '0-bush', 'linetype': 'ZIGZAG', 'ltscale': .1})
        note = model.add_mtext('测试', dxfattribs={'style': '_KCYD_DIM', 'layer': '0-bush标注', 'char_height': 560})
        self.assertEqual(preset.check(doc, 'YT79', '3ABFF'), [])
        edge.dxf.ltscale = .005
        note.dxf.char_height = 700
        errors = preset.check(doc, 'YT79', '3ABFF')
        self.assertTrue(any('ZIGZAG' in issue for issue in errors))
        self.assertTrue(any('字高' in issue for issue in errors))
        tags[shapes[-1]] = DXFTag(340, '0')
        with self.assertRaisesRegex(ValueError, '形文件'):
            preset.signature(doc)


if __name__ == '__main__':
    unittest.main()

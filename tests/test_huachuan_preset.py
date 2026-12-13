import json
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import huachuan_preset as hp


@unittest.skipUnless((ROOT / 'assets/huachuan-09/symbols-and-fills.dxf').is_file(), "Requires the optional project reference assets")
class HuayongPresetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = json.loads(hp.PRESET.read_text(encoding='utf-8'))
        cls.library = ezdxf.readfile(hp.LIBRARY)

    def test_preset_identity_and_aliases(self):
        self.assertEqual(hp.resolve_preset_alias(), 'huayong')
        self.assertEqual(hp.load_planting_preset()['preset_id'], 'huayong')
        self.assertEqual(hp.resolve_preset_alias('  '), 'huayong')
        self.assertEqual(self.index['preset'], 'huayong')
        self.assertEqual(self.index['preset_id'], 'huayong')
        self.assertEqual(self.index['name'], '华甬预设')
        self.assertTrue(self.index['no_solid_color_fill'])
        for alias in ('华甬预设', '华甬', 'huayong', '预设01', 'preset_01', 'ningbo', '宁波'):
            self.assertEqual(hp.resolve_preset_alias(alias), 'huayong')
        with self.assertRaises(ValueError):
            hp.resolve_preset_alias('unknown_preset')

    def test_default_linework_checks_nested_entities_and_layouts(self):
        drawing = ezdxf.new()
        hp.verify_linework(drawing)
        block = drawing.blocks.new('bad-hatch')
        hatch = block.add_hatch()
        with self.assertRaises(ValueError):
            hp.verify_linework(drawing)
        block.delete_entity(hatch)
        drawing.layout().add_line((0, 0), (1, 1)).rgb = (80, 90, 100)
        with self.assertRaises(ValueError):
            hp.verify_linework(drawing)

    def test_multiple_sheet_scales_preserve_zigzag_and_main_viewport(self):
        drawing = ezdxf.new(units=4)
        drawing.layers.new('01-视口', dxfattribs={'plot': 0})
        for scale in (100, 400):
            sheet = drawing.layouts.new(f'LH-{scale}')
            sheet.page_setup(size=(594, 420))
            sheet.dxf_layout.dxf.layout_flags = 3
            view = sheet.add_viewport((297, 210), (520, 330), (0, 0), 330 * scale,
                                      dxfattribs={'layer': '01-视口'})
            hp.prepare_planting_layout(sheet)
            self.assertEqual(sheet.dxf_layout.dxf.layout_flags, 2)
            self.assertEqual(sheet.query('VIEWPORT[id==1]').first.dxf.layer, '0')
            self.assertEqual(view.dxf.layer, '01-视口')
        self.assertEqual(drawing.header['$PSLTSCALE'], 0)
        with self.assertRaises(ValueError):
            hp.prepare_planting_layout(drawing.modelspace())

    def test_default_apply_rejects_solid_before_publishing(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'base.dxf'
            output = Path(directory) / 'plan.dxf'
            drawing = ezdxf.new(units=4)
            drawing.modelspace().add_hatch()
            drawing.saveas(source)
            with self.assertRaisesRegex(ValueError, '实心填充'):
                hp.apply(source, output, {})
            self.assertFalse(output.exists())

    def test_library_has_zero_solid_hatches_and_zero_rgb(self):
        auditor = self.library.audit()
        self.assertEqual(auditor.errors, [])
        self.assertEqual(auditor.fixes, [])
        for blk in self.library.blocks:
            for entity in blk:
                if entity.dxftype() == 'HATCH':
                    self.assertFalse(entity.dxf.solid_fill, f'Solid hatch found in {blk.name}')
                    self.assertIsNone(entity.gradient, f'Gradient hatch found in {blk.name}')
                self.assertFalse(entity.dxf.hasattr('true_color'), f'RGB color found in {blk.name}')

    def test_all_35_plant_blocks_preserve_aci_and_embedded_species(self):
        plant_rows = [row for row in self.index['plant_rows'] if 'block' in row]
        self.assertEqual(len(plant_rows), 35)
        expected_samples = {
            'T01': ('樟A', 3, 7),
            'T03': ('金A', 72, 72),
            'T08': ('丛生朴', 51, 51),
            'M01': ('吉野A', 211, 211),
            'M06': ('红梅', 1, 1),
            'B01': ('桐A', 3, 3),
            'B10': ('银姬', 2, 2),
        }
        rows_by_id = {row['id']: row for row in plant_rows}
        for row in plant_rows:
            blk = self.library.blocks[row['block']]
            txts = [e for e in blk if e.dxftype() in ('TEXT', 'MTEXT')]
            geom = [e for e in blk if e.dxftype() not in ('TEXT', 'MTEXT')]
            self.assertEqual(len(txts), 1, f"{row['id']} should keep 1 embedded species text")
            self.assertGreaterEqual(len(geom), 2, f"{row['id']} should keep vector geometry")
            self.assertEqual(txts[0].dxf.style, hp.SYMBOL_TEXT_STYLE)
            for entity in blk:
                self.assertTrue(1 <= entity.dxf.color <= 255, f"{row['id']} has unresolved color {entity.dxf.color}")
        for code, (label_txt, geom_aci, txt_aci) in expected_samples.items():
            row = rows_by_id[code]
            self.assertEqual(row['embedded_species_label'], label_txt)
            self.assertEqual(row['symbol_aci'], geom_aci)
            self.assertEqual(row['text_aci'], txt_aci)

    def test_reject_solid_gradient_and_rgb_in_build_hatch(self):
        doc = ezdxf.new('R2013', units=4)
        ms = doc.modelspace()
        rect = [(0, 0), (5000, 0), (5000, 5000), (0, 5000)]
        with self.assertRaises(ValueError):
            hp.build_hatch(ms, '01-草坪', {'name': 'SOLID', 'solid': True, 'color': 3, 'rgb': None, 'lines': [], 'pattern_type': 0, 'double': 0}, rect)
        with self.assertRaises(ValueError):
            hp.build_hatch(ms, '01-草坪', {'name': 'CROSS', 'solid': False, 'color': 78, 'rgb': [100, 180, 90], 'lines': [], 'pattern_type': 0, 'double': 0}, rect)
        with self.assertRaises(ValueError):
            hp.build_hatch(ms, '01-草坪', {'name': 'GRAD', 'solid': False, 'color': 78, 'rgb': None, 'gradient': {'name': 'LINEAR', 'color1': [1, 2, 3], 'color2': [4, 5, 6], 'rotation': 0, 'centered': 0, 'one_color': 0, 'tint': 0}, 'lines': [], 'pattern_type': 0, 'double': 0}, rect)

    def test_apply_end_to_end_pure_linework_and_unified_annotations(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_dxf = tmp_dir / 'base.dxf'
            out_dxf = tmp_dir / 'out.dxf'
            base = ezdxf.new('R2013', units=4)
            base.header['$LTSCALE'] = 1000.0
            ms = base.modelspace()
            lawn_h = ms.add_lwpolyline([(0, 0), (12000, 0), (12000, 8000), (0, 8000)], close=True).dxf.handle
            flower_h = ms.add_lwpolyline([(15000, 0), (23000, 0), (23000, 6000), (15000, 6000)], close=True).dxf.handle
            gc_h = ms.add_lwpolyline([(0, 12000), (10000, 12000), (10000, 18000), (0, 18000)], close=True).dxf.handle
            base.saveas(src_dxf)

            instructions = {
                'plot_scale': 300,
                'plants': [
                    {'id': 'T01', 'xy_mm': [5000, 4000], 'scale': 1.0},
                    {'id': 'T11', 'species_label': '乌桕', 'xy_mm': [9000, 4000], 'scale': 1.0},
                    {'id': 'M06', 'xy_mm': [18000, 3000], 'scale': 1.0, 'annotation': {'at_mm': [20500, 5000]}},
                ],
                'fills': [
                    {'id': 'lawn', 'boundary': lawn_h, 'annotation': {'at_mm': [6000, 6000]}},
                    {'id': 'flower', 'boundary': flower_h, 'annotation': {'at_mm': [19000, 4500]}},
                ],
                'groundcovers': [
                    {'id': 'G09', 'name': '麦冬', 'boundary': gc_h, 'annotation': {'at_mm': [5000, 15000]}},
                ],
            }
            hp.apply(src_dxf, out_dxf, instructions)

            result = ezdxf.readfile(out_dxf)
            auditor = result.audit()
            self.assertEqual(auditor.errors, [])

            hatches = list(result.modelspace().query('HATCH'))
            self.assertEqual(len(hatches), 2)
            for hatch in hatches:
                self.assertFalse(hatch.dxf.solid_fill)
                self.assertFalse(hatch.dxf.hasattr('true_color'))
            hatch_map = {h.dxf.layer: h for h in hatches}
            self.assertIn('01-草坪', hatch_map)
            self.assertEqual(hatch_map['01-草坪'].dxf.pattern_name, 'CROSS')
            self.assertEqual(hatch_map['01-草坪'].dxf.color, 78)
            self.assertIn('01-花境', hatch_map)
            self.assertEqual(hatch_map['01-花境'].dxf.pattern_name, '花圃')
            self.assertEqual(hatch_map['01-花境'].dxf.color, 200)
            self.assertEqual(len(hatch_map['01-花境'].pattern.lines), 4)

            inserts = list(result.modelspace().query('INSERT'))
            self.assertEqual(len(inserts), 3)
            custom_ins = [ins for ins in inserts if '乌桕' in ins.dxf.name]
            self.assertEqual(len(custom_ins), 1)
            custom_blk = result.blocks[custom_ins[0].dxf.name]
            custom_txts = [e.plain_text() for e in custom_blk if e.dxftype() == 'TEXT']
            self.assertEqual(custom_txts, ['乌桕'])

            gc_lines = [e for e in result.modelspace().query('LWPOLYLINE') if e.dxf.layer == '01-地被']
            self.assertEqual(len(gc_lines), 1)
            self.assertEqual(gc_lines[0].dxf.linetype, 'ZIGZAG')
            self.assertEqual(gc_lines[0].dxf.color, 200)
            self.assertAlmostEqual(gc_lines[0].dxf.ltscale, 0.005, places=6)

            anno_layer = result.layers.get('01-种植标注')
            self.assertEqual(anno_layer.dxf.color, 1)
            anno_txts = list(result.modelspace().query('TEXT'))
            self.assertEqual(len(anno_txts), 4)
            txt_values = {t.plain_text() for t in anno_txts}
            self.assertEqual(txt_values, {'红梅', '草坪 96.0m²', '花境 48.0m²', '麦冬 60.0m²'})
            for t in anno_txts:
                self.assertEqual(t.dxf.layer, '01-种植标注')
                self.assertEqual(t.dxf.style, 'HY-ANNO')
                self.assertEqual(t.dxf.color, 256)
            anno_dots = [c for c in result.modelspace().query('CIRCLE') if c.dxf.layer == '01-种植标注']
            anno_leaders = [p for p in result.modelspace().query('LWPOLYLINE') if p.dxf.layer == '01-种植标注']
            self.assertEqual(len(anno_dots), 4)
            self.assertEqual(len(anno_leaders), 4)

    def test_draw_legend_table_uses_real_blocks_and_vector_swatches(self):
        doc = ezdxf.new('R2013', units=4)
        ms = doc.modelspace()
        hp.draw_legend_table(
            ms,
            (0, 200),
            plant_items=[
                ('乔木', [
                    {'id': 'T01', 'qty_text': '12 株'},
                    {'id': 'T11', 'species_label': '乌桕', 'label': '乌桕', 'qty_text': '6 株'},
                ]),
            ],
            surface_items=[
                {'kind': 'lawn', 'label': '草坪', 'qty_text': '850.0 m²'},
                {'kind': 'flower', 'label': '花境', 'qty_text': '120.5 m²'},
                {'kind': 'groundcover', 'label': '麦冬', 'qty_text': '430.0 m²'},
            ],
            index=self.index,
        )
        auditor = doc.audit()
        self.assertEqual(auditor.errors, [])
        inserts = list(ms.query('INSERT'))
        self.assertEqual(len(inserts), 2)
        hatches = list(ms.query('HATCH'))
        self.assertEqual(len(hatches), 2)
        for h in hatches:
            self.assertFalse(h.dxf.solid_fill)
            self.assertFalse(h.dxf.hasattr('true_color'))
        self.assertEqual({h.dxf.pattern_name for h in hatches}, {'CROSS', '花圃'})
        gc_swatches = [e for e in ms.query('LWPOLYLINE') if e.dxf.layer == '01-地被']
        self.assertEqual(len(gc_swatches), 1)
        self.assertEqual(gc_swatches[0].dxf.linetype, 'ZIGZAG')


if __name__ == '__main__':
    unittest.main()

import json
import math
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

import ezdxf
from shapely.geometry import Point, box

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from board_style import color_geometry
from classify_landscape_cad import classify
from hardscape import detail_role, element_report, footprint, placed_details, plan_elements
from inspect_psd import inspect
from landscape_elements import ELEMENTS
from planting_design import eligible_beds
from prepare_print_board import GROUP, _loops_to_polygon, visible_face_edges
from site_details import bind_stone_finishes, collect_site_details, prepare_facilities


def rectangle(layout, layer, left, bottom, width, depth):
    return layout.add_lwpolyline([(left, bottom), (left+width, bottom), (left+width, bottom+depth),
                                  (left, bottom+depth)], close=True, dxfattribs={'layer': layer})


def classify_elements(doc, frames=()):
    return element_report(doc, placed_details(doc), frames)


def example():
    doc = ezdxf.new('R2010', units=6)
    model = doc.modelspace()
    rectangle(model, '景观条石', 1, 1, 2, .45)
    rectangle(model, '条石坐凳', 1, 2, 2, .45)
    stairs = doc.blocks.new('亲水景观台阶')
    rectangle(stairs, '0', 0, 0, 3, 1.2)
    for depth in (.3, .6, .9):
        stairs.add_line((0, depth), (3, depth))
    model.add_blockref(stairs.name, (6, 1), dxfattribs={'rotation': 31})
    crossing = doc.blocks.new('草坪石板汀步')
    for index in range(4):
        rectangle(crossing, '0', index*.7, 0, .45, .85)
    model.add_blockref(crossing.name, (1, 4))
    roof = doc.blocks.new('景观廊架')
    hatch = roof.add_hatch(dxfattribs={'layer': '屋盖轮廓'})
    hatch.paths.add_polyline_path([(0,0),(4,0),(4,3),(0,3)], is_closed=True, flags=1)
    hatch.paths.add_polyline_path([(1,1),(3,1),(3,2),(1,2)], is_closed=True, flags=0)
    roof.add_circle((.2,.2), .1, dxfattribs={'layer': '廊架立柱'})
    model.add_blockref(roof.name, (5, 5))
    return doc


class LandscapeElementsTest(unittest.TestCase):
    def test_functions_are_not_materials(self):
        cases = {'条石': 'strip_stone', '景观条石': 'strip_stone', '石条凳': 'stone_bench',
                 '条石座椅': 'stone_bench', '花岗岩条石坐凳': 'stone_bench', '坐凳-条石': 'stone_bench',
                 '条石椅': 'stone_bench', '石条椅': 'stone_bench', '廊架下绿化': 'review',
                 '条石挡墙': 'wall', '条石压顶': 'wall_top', '条石铺装': 'stone_paving',
                 '石板汀步': 'stepping_stone', '条石汀步': 'stepping_stone', 'STEPPING_STONES': 'stepping_stone',
                 '亲水条石台阶': 'landscape_steps', 'outdoor stairs': 'landscape_steps',
                 '景观廊架': 'pergola', 'PERGOLA_01': 'pergola', '置石': 'landscape_rock',
                 '条石座椅及台阶': 'review', '廊架及座椅': 'review', '台阶坡道': 'review',
                 '花岗石凳': 'review', '座椅': 'review', '石材踏步': 'review', '踏步石': 'review'}
        for name, role in cases.items():
            with self.subTest(name=name):
                self.assertEqual(detail_role(name)['role'], role)
        for name in ('STAIR', '台阶标注', '廊架投影', '廊架柱', '拆除条石座椅', '条石立面', '汀步图例', '台阶详图',
                     '等高线', '防滑条', '台阶栏杆', '条石收边', '路缘条石', 'stepper', '景石'):
            with self.subTest(name=name):
                self.assertNotIn((detail_role(name) or {}).get('role'), ELEMENTS)

    def test_cad_roundtrip_and_short_labels(self):
        doc = example()
        model = doc.modelspace()
        for index, name in enumerate(('条石座椅', '花岗岩汀步', 'STEPPING_STONES', '汀步采用石材，详见节点')):
            model.add_text(name, dxfattribs={'insert': (20, index*2)})
        with tempfile.TemporaryDirectory() as directory:
            drawing = Path(directory)/'examples.dxf'
            doc.saveas(drawing)
            result = classify(drawing)['classification']
            summary = result['landscape_elements']
            self.assertEqual(summary['by_role'], dict(strip_stone=1, stone_bench=1, landscape_steps=1,
                                                       stepping_stone=4, pergola=1))
            self.assertEqual(summary['review_count'], 0)
            self.assertEqual(len(next(row for row in summary['items'] if row['role']=='landscape_steps')['tread_handles']), 3)
            labels = result['annotation_categories_present']
            self.assertEqual(labels['汀步']['source_count'], 2)
            self.assertIn('条石座椅', labels)
            self.assertNotIn('景观条石', labels)
            self.assertNotIn('台阶', labels)
            self.assertNotIn('景观台阶', labels)
            mapping = Path(directory)/'项目映射.json'
            mapping.write_text(json.dumps({'units':'m','dimension_handles':['NONEXISTENT']}), 'utf-8')
            blocked = classify(drawing)['classification']['landscape_elements']
            self.assertEqual(blocked['scan_status'], 'invalid_mapping')
            self.assertFalse(blocked['items'])

    def test_nested_arcs_and_rechecked_source_handles(self):
        doc = ezdxf.new('R2010')
        outer = doc.blocks.new('节点组合')
        pieces = doc.blocks.new('屋面')
        style = {'layer':'YYY廊架'}
        first = pieces.add_line((0, 0), (4, 0), dxfattribs=style)
        pieces.add_arc((4, 1), 1, 270, 90, dxfattribs=style)
        pieces.add_line((0, 2), (4, 2), dxfattribs=style)
        last = pieces.add_arc((0, 1), 1, 90, 270, dxfattribs=style)
        child = outer.add_blockref(pieces.name, (0,0), dxfattribs={'rotation': 14})
        model = doc.modelspace()
        parent = model.add_blockref(outer.name, (10, 10), dxfattribs={'rotation': 25,'xscale':-2, 'yscale':2})
        model.add_blockref(outer.name, (100,100))
        items, reviews = plan_elements(doc, placed_details(doc), [box(-10,-10,25,25)])
        self.assertEqual(len(items), 1)
        rule = items[0]['rule']
        self.assertEqual(rule['path'], [parent.dxf.handle,child.dxf.handle,first.dxf.handle])
        self.assertEqual(len(rule['edge_handles']), 4)
        self.assertAlmostEqual(items[0]['shape'].area, (8+math.pi)*4, delta=.1)
        self.assertEqual(reviews[0]['reason'], 'outside_frame')
        last.dxf.center = (.002, 1)
        with self.assertRaises(ValueError):
            footprint(doc, rule)
        self.assertEqual(classify_elements(doc)['footprint_count'], 0)

    def test_unique_label_not_nearest_bbox(self):
        doc = ezdxf.new('R2010')
        model = doc.modelspace()
        bench = rectangle(model, 'YYY坐凳', 0, 0, 2, .5)
        label = model.add_text('条石座椅', dxfattribs={'insert': (1,.2)})
        rectangle(model, '景观轮廓', 3, 0, 2, .5)
        model.add_text('条石座椅', dxfattribs={'insert': (3,.5)})
        rectangle(model, '景观轮廓', 6, 0, 2, .5)
        rectangle(model, '景观轮廓', 6.1, 0, 2, .5)
        model.add_text('条石座椅', dxfattribs={'insert': (7,.2)})
        rectangle(model, '景观轮廓', 9, 0, 2, .5)
        model.add_text('条石座椅', dxfattribs={'insert': (10,.2)})
        model.add_text('亲水台阶', dxfattribs={'insert': (10,.3)})
        result = classify_elements(doc)
        self.assertEqual(result['footprint_count'], 1)
        rule = result['items'][0]
        self.assertEqual(rule['path'], [bench.dxf.handle])
        self.assertEqual(rule['label_handle'], label.dxf.handle)
        label.dxf.insert = (1,2)
        with self.assertRaises(ValueError):
            footprint(doc, rule)
        label.dxf.insert = (1,.2)
        label.dxf.text = '木座椅'
        with self.assertRaises(ValueError):
            footprint(doc, rule)

    def test_annotation_arrows_and_mixed_uses(self):
        doc = ezdxf.new('R2010', units=4)
        model = doc.modelspace()
        for index, layer in enumerate(('台阶箭头','台阶上行箭头','景观台阶坡向','台阶灯','台阶侧带','台阶两侧绿地')):
            offset = 400*index
            model.add_lwpolyline([(offset,0),(offset+300,60),(offset,120)], close=True, dxfattribs={'layer':layer})
        for index, layer in enumerate(('汀步式铺地','汀步式铺砖','汀步排版','汀步步道铺砖','碎石、汀步等景观路')):
            rectangle(model, layer, index*5500, 200, 5000, 1800)
        for index, name in enumerate(('木坐凳','木质座椅','条石压顶','石材铺装','台阶','汀步')):
            rectangle(model, '条石座椅', index*2000, 2500, 1800, 450)
            model.add_text(name, dxfattribs={'insert':(index*2000+900,2700)})
        anonymous = rectangle(model, '0', 0, 4000, 1800, 450)
        model.add_text('条石座椅', dxfattribs={'insert':(900,4200)})
        result = classify_elements(doc)
        self.assertFalse(result['items'])
        reviews = {row['path'][0]:row['reason'] for row in result['review']}
        self.assertEqual(reviews[anonymous.dxf.handle], 'anonymous_outline')
        self.assertEqual(len(reviews), 12)

    def test_complementary_evidence_is_not_a_material_conflict(self):
        doc = ezdxf.new('R2010')
        model = doc.modelspace()
        for index, (layer, text) in enumerate((('景观条石','休闲坐凳'), ('YYY坐凳','花岗岩条石'),
                                              ('条石','木质坐凳'), ('条石座椅','条石压顶'))):
            rectangle(model, layer, index*3, 0, 2, .45)
            model.add_text(text, dxfattribs={'insert':(index*3+1,.2)})
        result = classify_elements(doc)
        self.assertEqual([item['role'] for item in result['items']], ['stone_bench','stone_bench'])
        self.assertTrue(all(item['basis']=='linked_label' for item in result['items']))
        self.assertEqual(result['review_count'], 2)

    def test_elliptical_stepping_stone_and_partial_ellipse(self):
        doc = ezdxf.new('R2010', units=4)
        model = doc.modelspace()
        complete = model.add_ellipse((0,0), (300,0), 2/3, dxfattribs={'layer':'汀步'})
        model.add_ellipse((850,0), (300,0), 2/3, end_param=math.pi, dxfattribs={'layer':'汀步'})
        items, reviews = plan_elements(doc,placed_details(doc))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['rule']['path'], [complete.dxf.handle])
        self.assertAlmostEqual(items[0]['shape'].area/(math.pi*300*200), 1, delta=.001)
        self.assertEqual(reviews[0]['reason'], 'open_or_branched_edges')

    def test_psd_footprints_not_backgrounds_and_shadows(self):
        from PIL import Image
        from psd_tools import PSDImage

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'layers.psd'
            psd = PSDImage.new('RGB',(128,128))
            for index, name in enumerate(('台阶两侧绿地','台阶侧带','条石座椅 · 投影','条石座椅','条石','景观台阶','廊架','汀步')):
                layer = psd.create_pixel_layer(Image.new('RGBA',(50,8),'gray'), top=12*index)
                layer.name = name
            psd.save(source)
            inventory = inspect(source, Path(directory), 0)
            assets = json.loads(Path(inventory['asset_index']).read_text(encoding='utf-8'))['assets']
            self.assertEqual(Counter(item['role'] for item in assets if item['role'] in ELEMENTS),
                             Counter({role:1 for role in ELEMENTS}))
            self.assertEqual(sum(item['role']=='shadow' for item in assets), 1)

    def test_mixed_evidence_and_closed_objects_rejected(self):
        doc = ezdxf.new('R2010')
        model = doc.modelspace()
        for index, layer in enumerate(('景观条石','条石坐凳','台阶及坡道','汀步图例','坐凳','石材踏步','仿石条石座椅','拆除台阶')):
            rectangle(model, layer, index*4, 0, 1, 1)
        for layer in ('景观条石','条石座椅'):
            rectangle(model, layer, 1, 4, 2, .5)
        for index in range(3):
            rectangle(model, '汀步', 1+index, 6, 1, .5)
        doc.layers.add('隐藏汀步').off()
        rectangle(model, '隐藏汀步', 1, 8, .5, .5)
        doc.layout().add_circle((0, 0), 1, dxfattribs={'layer': '汀步'})
        detail = doc.blocks.new('廊架大样')
        rectangle(detail, '廊架', 0, 0, 3, 2)
        model.add_blockref(detail.name, (30, 10))
        result = classify_elements(doc)
        self.assertEqual(result['items'], [])
        reasons = Counter(row['reason'] for row in result['review'])
        self.assertEqual((reasons['not_elongated'], reasons['conflicting_functions'], reasons['no_open_gap']), (2, 2, 3))

    def test_render_and_planting_use_same_footprints(self):
        doc = example()
        frame = [0, 0, 120, 110]
        border = dict(name='用地', loops=[[(0,0),(120,0),(120,110),(0,110)]])
        geom = {'site': [border], 'planting':[dict(border, name='BED 植物') ]}
        cfg = {'dpi':254,'scale':1000,'training':{'surfaces':[]},'map_frame':frame,'paint':{'dark':True}}
        details, _ = collect_site_details(doc, cfg, [], geom, lambda point: (point[0]*10,point[1]*10), _loops_to_polygon)
        self.assertEqual({item['group'] for item in details['footprints']}, set(ELEMENTS))
        self.assertEqual(len({GROUP[role] for role in ELEMENTS}), 5)
        bind_stone_finishes(cfg, details)
        self.assertFalse(cfg['training']['surfaces'])
        self.assertEqual(len(geom['landscape_steps'][0]['tread_lines']), 3)
        lines = visible_face_edges(geom, frame)
        self.assertTrue(all(line in lines for line in geom['landscape_steps'][0]['tread_lines']))
        shadows = prepare_facilities(cfg, geom, details, [], _loops_to_polygon)
        self.assertEqual(len(shadows), 2)
        bench = next(item for item in details['footprints'] if item['role']=='stone_bench')
        self.assertEqual(bench['shadow']['height_basis'], 'presentation_default')
        self.assertEqual(len(_loops_to_polygon(geom['pergola'][0]['loops']).interiors), 1)
        bed = eligible_beds(geom, {'beds':['BED']}, frame)['BED']
        self.assertFalse(bed.contains(Point(12,42)))
        self.assertTrue(bed.contains(Point(16,42)))
        self.assertTrue(bed.contains(Point(55,55)))
        self.assertAlmostEqual(bed.area, 120*110-2*20*4.5-4*4.5*8.5-30*12)

    def test_scale_and_repeated_instances(self):
        doc = ezdxf.new('R2010', units=4)
        group = doc.blocks.new('汀步')
        rectangle(group, '0', 0, 0, 450, 700)
        for row in range(20):
            for column in range(50):
                doc.modelspace().add_blockref(group.name, (column*600,row*1000))
        doc.modelspace().add_blockref(group.name, (0,0))
        result = classify_elements(doc)
        self.assertEqual(result['footprint_count'], 1000)
        self.assertEqual([item['reason'] for item in result['review']], ['duplicate_outline'])

    def test_style_reuse_and_reviewed_color(self):
        doc = example()
        strip = next(item for item in classify_elements(doc)['items'] if item['role']=='strip_stone')
        reviewed = dict(role='strip_stone',path=strip['path'],color='AAAAAA',name='主景条石')
        cfg = {'training':{'surfaces':[]},'hardscape_objects':[reviewed]}
        geom = {'site':[dict(name='用地', color='909090', loops=[[(0,0),(12,0),(12,12),(0,12)]])]}
        collect_site_details(doc, cfg, [], geom, lambda point: (point[0],point[1]), _loops_to_polygon)
        for color in ('AABBCC','454C56'):
            cfg['paint'] = dict(colors={'stone':color}, palette_active=False)
            color_geometry(cfg, geom, {})
            self.assertEqual([item['color'] for item in geom['stepping_stone']], [color]*4)
            self.assertEqual([item['color'] for item in geom['strip_stone']], ['AAAAAA'])

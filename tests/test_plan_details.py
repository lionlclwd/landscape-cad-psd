import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf
import numpy as np
from PIL import Image, ImageDraw

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from hardscape import detail_role, footprint, placed_details
from prepare_print_board import _loops_to_polygon, apply_style_recipe
from site_details import bind_stone_finishes, collect_site_details, prepare_facilities
from trained_plan_assets import (PLAN_LIBRARY, defringe_rgba, file_hash, material_tasks, material_worker,
                                 measure_white_fringe, read, scale_crowns, validate_texture_use)


def example_drawing():
    doc = ezdxf.new('R2010')
    doc.units = 6
    layers = ('石材碎拼铺装','花岗岩压顶','标识图形','素混凝土挡土墙','置石','石材饰面',
              '石材','图签','入口引线','关闭的石材铺装','石材铺装')
    for layer in layers:
        doc.layers.new(layer)
    model = doc.modelspace()
    def rectangle(layout, layer, x, y, width, height):
        return layout.add_lwpolyline([(x,y),(x+width,y),(x+width,y+height),(x,y+height)],
                                     close=True, dxfattribs={'layer':layer})
    rectangle(model, layers[0], 0, 0, 16, 7)
    rectangle(model, layers[3], 1, 1.1, 8, .54)
    model.add_lwpolyline([(10,2.3),(10.4,1.5),(11.2,1.4),(11.6,1.9),(11.3,2.4),(10.6,2.6)],
                         close=True, dxfattribs={'layer':layers[4]})
    wall = doc.blocks.new('入口LOGO挡墙')
    rectangle(wall, '0', 0, 0, 10, .9)
    rectangle(wall, layers[1], .08, .09, 9.84, .72)
    logo = wall.add_hatch(dxfattribs={'layer':layers[2]})
    logo.paths.add_polyline_path([(4.9,.12),(5.65,.45),(4.9,.78),(4.15,.45)], is_closed=True, flags=1)
    logo.paths.add_polyline_path([(4.9,.32),(5.17,.45),(4.9,.58),(4.63,.45)], is_closed=True, flags=0)
    assembly = doc.blocks.new('入口组合')
    assembly.add_blockref(wall.name, (0,0), dxfattribs={'rotation':3})
    model.add_blockref(assembly.name, (2,4), dxfattribs={'rotation':3})
    # Each distractor has closed geometry or an apparently meaningful name.
    rectangle(model, layers[5], 4, 2, 2, .3)
    rectangle(model, layers[6], 4, 3, 2, .3)
    rectangle(model, layers[9], 6, 3, 2, .3)
    doc.layers.get(layers[9]).off()
    rectangle(model, layers[10], 30, 30, 5, 5)
    model.add_text('LOGO挡墙', dxfattribs={'layer':layers[8], 'insert':(7,3)})
    title = doc.blocks.new('框01')
    title.add_text('设计单位', dxfattribs={'layer':layers[7]})
    title.add_blockref(wall.name, (0,0))
    model.add_blockref(title.name, (0,0))
    doc.layout().add_blockref(wall.name, (3,3))
    return doc


def example_geometry(doc, project):
    ring = [project(p) for p in ((-1,-1),(17,-1),(17,8),(-1,8))]
    geom = {'site':[dict(name='S', color='EBEFE6', loops=[ring])]}
    cfg = {'scale':100, 'dpi':100, 'training':{'surfaces':[]}}
    details, _ = collect_site_details(doc,cfg,[],geom,project,_loops_to_polygon)
    bind_stone_finishes(cfg,details)
    return cfg, geom, details


class PlanDetailsTest(unittest.TestCase):
    def test_facility_footprints_and_directional_shadows(self):
        doc = ezdxf.new('R2010')
        model = doc.modelspace()
        for name in ('管理用房', '建筑轮廓', '屋盖轮廓', '雕塑小品', '雕塑立面', '公厕指示牌'):
            doc.layers.new(name)

        def rectangle(layout, layer, x, y, w, h):
            return layout.add_lwpolyline([(x,y), (x+w,y), (x+w,y+h), (x,y+h)], close=True,
                                         dxfattribs={'layer':layer})

        office = rectangle(model, '管理用房', 2, 4, 8, 5)
        restroom = rectangle(model, '建筑轮廓', 14, 4, 6, 5)
        label = model.add_text('公厕', dxfattribs={'insert': (16, 6)})
        model.add_text('卫生间', dxfattribs={'insert': (33, 5)})
        roof = doc.blocks.new('景观廊架')
        hatch = roof.add_hatch(dxfattribs={'layer':'屋盖轮廓'})
        hatch.paths.add_polyline_path([(-3,-2), (3,-2), (3,2), (-3,2)], is_closed=True, flags=1)
        hatch.paths.add_polyline_path([(-1,-1), (1,-1), (1,1), (-1,1)], is_closed=True, flags=0)
        roof.add_circle((-2, 1), .1)
        assembly = doc.blocks.new('设施组合')
        inner = assembly.add_blockref(roof.name, (0,0), dxfattribs={'rotation':10})
        outer = model.add_blockref(assembly.name, (27,7), dxfattribs={'rotation':20})
        sculpture = model.add_circle((35, 8), 1.2, dxfattribs={'layer':'雕塑小品'})
        model.add_circle((38, 8), 1, dxfattribs={'layer':'雕塑立面'})
        rectangle(model, '公厕指示牌', 36, 14, 2, 1)
        ignored = doc.blocks.new('雕塑大样')
        rectangle(ignored, '雕塑小品', 0, 0, 1, 1)
        model.add_blockref(ignored.name, (30, 16))
        rectangle(model, '建筑轮廓', 9, 19, 6, 4)
        rectangle(model, '建筑轮廓', 12, 19, 6, 4)
        model.add_text('公厕', dxfattribs={'insert': (13, 21)})

        project = lambda p: (p[0]*10, p[1]*10)
        frame = [0, 0, 420, 260]
        geom = {'site': [{'loops': [[(0,0), (420,0), (420,260), (0,260)]]}]}
        cfg = {'dpi': 254, 'scale': 1000, 'map_frame': frame,
               'training': {'shadow_preset': {'cast_offset_ratio': [-1, .5]}},
               'hardscape_objects': [dict(path=[office.dxf.handle], role='management_building',
                                          name='管理用房', color='BBBAB0', height_m=4.2)]}
        details, _ = collect_site_details(doc,cfg,[],geom,project,_loops_to_polygon)
        items = {row['role']: row for row in details['footprints']}
        self.assertEqual(len(details['footprints']), 4)
        self.assertEqual(items['restroom']['rule']['path'], [restroom.dxf.handle])
        self.assertEqual(items['restroom']['rule']['label_handle'], label.dxf.handle)
        self.assertEqual(items['sculpture']['rule']['path'], [sculpture.dxf.handle])
        self.assertEqual(items['pergola']['rule']['path'], [outer.dxf.handle, inner.dxf.handle, hatch.dxf.handle])
        self.assertEqual(len(_loops_to_polygon(geom['pergola'][0]['loops']).interiors), 1)
        shadows = prepare_facilities(cfg,geom,details,[],_loops_to_polygon)
        self.assertEqual(len(shadows), 4)
        self.assertEqual(items['management_building']['shadow']['height_basis'], 'project')
        self.assertEqual(items['restroom']['shadow']['height_basis'], 'presentation_default')
        for item in items.values():
            dx, dy = item['shadow']['offset_px']
            self.assertLess(dx, 0)
            self.assertAlmostEqual(dy / -dx, .5)
            shadow = next(row for row in shadows if row['name'] == item['shadow']['name'])
            self.assertGreater(_loops_to_polygon(shadow['loops']).area, 0)

    def test_semantic_evidence(self):
        expectations = [
            ('入口LOGO挡墙','wall',True,True,None), ('石材LOGO景墙','wall',True,False,'stone'),
            ('素混凝土挡土墙','wall',False,True,'concrete'), ('LOGO','sign_graphic',True,False,None),
            ('标识墙花岗岩压顶','wall_top',True,False,'stone'), ('挡墙干挂花岗岩','wall_face',False,True,'stone'),
            ('碎拼石铺装','stone_paving',False,False,'stone'), ('仿石铺装','imitation_paving',False,False,'stone_effect'),
            ('景石','landscape_rock',False,False,None), ('花岗岩','material_only',False,False,'stone'),
            ('挡墙及石材铺装','review',False,True,'stone'), ('小区入口形象墙','wall',True,False,None),
            ('LOGO_WALL','wall',True,False,None), ('石材或混凝土铺装','review',False,False,None)]
        for text, role, sign, retaining, finish in expectations:
            with self.subTest(text=text):
                result = detail_role(text)
                self.assertEqual((result['role'], result['signage'], result['retaining'], result['finish']),
                                 (role, sign, retaining, finish))
        for name in ('图签LOGO','标识墙图例','拆除挡土墙','仅有灰色双线','树池','塑胶跑道'):
            with self.subTest(text=name):
                self.assertIsNone(detail_role(name))

    @unittest.skipUnless((PLAN_LIBRARY / 'textures/random-flagstone.jpg').is_file(), "Requires the optional project reference assets")
    def test_dxf_occurrences_and_texture_masks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'fixture.dxf'
            example_drawing().saveas(path)
            doc = ezdxf.readfile(path)
            cfg, geom, details = example_geometry(doc, lambda p: (p[0]*16,p[1]*16))
            roles = sorted((r['role'],r['signage']) for r in details['footprints'])
            self.assertEqual(roles, sorted([('wall',True),('wall',False),('wall_top',True),
                                             ('stone_paving',False),('sign_graphic',True),('landscape_rock',False)]))
            self.assertFalse(any('图签' in row['source_name'] for row in placed_details(doc)))
            cap = next(i for i in details['footprints'] if i['role']=='wall_top')
            self.assertTrue(cap['retaining'])
            self.assertEqual(len(cap['rule']['path']),3)
            _, raw = footprint(doc,cap['rule'])
            x, y = .08, .09
            angle = math.radians(6)
            self.assertAlmostEqual(raw[0][0].x, 2+x*math.cos(angle)-y*math.sin(angle))
            self.assertAlmostEqual(raw[0][0].y, 4+x*math.sin(angle)+y*math.cos(angle))
            sign = _loops_to_polygon(geom['sign_graphics'][0]['loops'])
            self.assertEqual(len(sign.interiors),1)
            library = {r['id']:dict(r,path=str(PLAN_LIBRARY/r['file'])) for r in read(PLAN_LIBRARY/'catalog.json')['textures']}
            self.assertEqual({r['asset'] for r in cfg['training']['surfaces']},{'STONE-random-flagstone','STONE-light-coping'})
            for rule in cfg['training']['surfaces']:
                validate_texture_use(rule,library[rule['asset']])
            tasks = material_tasks(cfg,geom,{'materials':library},Path(tmp))
            cap_poly = _loops_to_polygon(geom['wall_tops'][0]['loops'])
            inside_cap = cap_poly.representative_point()
            for task in tasks.values():
                item = material_worker(task)
                with Image.open(item['file']) as image:
                    x = round(inside_cap.x) - item['left']
                    y = round(inside_cap.y) - item['top']
                    a = image.getpixel((x,y))[3]
                    self.assertEqual(a>0,task[1]['role']=='wall_top')
            facing = library['STONE-small-stone-facing']
            for role, group in [('wall_face','paving'),('wall_top','wall_tops'),('stone_paving','fields')]:
                with self.assertRaises(ValueError):
                    validate_texture_use(dict(role=role,groups=[group],name='错误部位'),facing)

    @unittest.skipUnless((PLAN_LIBRARY / 'textures/random-flagstone.jpg').is_file(), "Requires the optional project reference assets")
    def test_catalog_and_style_selection(self):
        catalog = read(PLAN_LIBRARY/'catalog.json')
        for row in catalog['trees']+catalog['symbols']+catalog['textures']:
            self.assertEqual(file_hash(PLAN_LIBRARY/row['file']),row.get('png_sha256') or row['sha256'])
        with tempfile.TemporaryDirectory() as tmp:
            for profile,scale in [('woodland-pond',150),('fine-leaf-lawn',500),('warm-canopy-court',800),('watercolor-depth',1500)]:
                path = Path(tmp)/'recipe.json'
                path.write_text(json.dumps({'base_profile_id':profile}),'utf8')
                cfg, _ = apply_style_recipe({'scale':scale},path)
                expected = scale_crowns(profile,scale)
                self.assertTrue(expected)
                self.assertEqual(cfg['training']['small_crowns'],expected)
                self.assertTrue(all(next(r for r in catalog['trees'] if r['id']==key)['single_tree_usable'] for key in expected))

    def test_defringe_preserves_drawn_branch(self):
        image = Image.new('RGBA',(64,64))
        pen = ImageDraw.Draw(image)
        pen.ellipse((3,3,60,60),fill=(235,237,234,110))
        pen.ellipse((6,6,57,57),fill=(76,116,61,255))
        pen.line((20,40,45,21),fill='white',width=2)
        cleaned = defringe_rgba(image,'edge_only')
        self.assertEqual(image.getpixel((30,32)),cleaned.getpixel((30,32)))
        self.assertLess(measure_white_fringe(cleaned)['white_edge_ratio'],measure_white_fringe(image)['white_edge_ratio'])
        self.assertFalse(np.any(np.asarray(cleaned)[:2,:,3]))


if __name__ == '__main__':
    unittest.main()

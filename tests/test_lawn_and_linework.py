import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageChops
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL/'scripts'))
from board_style import color_geometry, linework_color
from crown_sources import read_source_layers
from lawn_overlay import lawn_grid, overlay_crop, prepare_lawn_layers
from native_brush import water_grain_field
from prepare_print_board import (apply_style_recipe, bind_board_case, composite_region,
                                 named_recipe, rectangle, visible_face_edges)
from reference_materials import compare_materials
from reference_details import bank_wash, place_figures, stone_edge, walk_barriers
from site_light import effect_domains
from trained_plan_assets import file_hash, texture_window


class PlanLineworkTests(unittest.TestCase):
    def test_all_recipes_render_white_and_allow_a_project_ink(self):
        brief = SKILL/'references/xincheng-print.json'
        cfg = json.loads(brief.read_text('utf8'))
        profiles = json.loads((brief.parent/'style-profiles.json').read_text('utf8'))['profiles']
        original = [[(10, 10), (30, 20)]]
        for profile in profiles:
            recipe = named_recipe(brief, profile['id'])
            self.assertEqual(recipe['shadow_and_linework']['linework_tint_hex'], 'FFFFFF')
            for override in (None, '#607080'):
                with self.subTest(style=profile['id'], override=override):
                    styled, _ = apply_style_recipe(cfg, recipe)
                    if override:
                        styled['presentation']['linework_color'] = override
                    selected = override or '#FFFFFF'
                    shape = rectangle('球场标线', 10, 10, 20, 2, 'FAFCF2')
                    details = {'设计地形线': [('#54545A', 1.4, original)]}
                    color_geometry(styled, {'court_lines': [shape]}, details)
                    self.assertEqual({row[0] for row in styled['line_styles'].values()}, {selected})
                    self.assertEqual(shape['color'], selected[1:])
                    self.assertEqual(details['设计地形线'], [(selected, 1.4, original)])
                    self.assertNotEqual(styled['paint']['ink'], selected[1:])
        with self.assertRaises(ValueError):
            linework_color({'presentation': {'linework_color': 'fff'}})

    def test_only_visible_boundaries_and_holes_are_stroked(self):
        water = rectangle('clipped planning water', 0, 0, 100, 30, '7F9BA3')
        lawn = rectangle('lawn', 5, 35, 90, 60, 'A4BE80')
        lawn['loops'] += rectangle('hole', 60, 70, 10, 10, 'FFFFFF')['loops']
        paving = rectangle('paving', 45, 25, 10, 60, 'CABDB0')
        geom = dict(water_context=[water],fields=[lawn],paving=[paving])
        edges = unary_union([LineString(path) for path in visible_face_edges(geom,(0,0,100,100))])
        for point in ((40,35),(60,75),(45,40),(25,30)):
            self.assertLess(edges.distance(Point(point)), .001)
        for point in ((0,12),(30,0),(50,35),(50,30)):
            self.assertGreater(edges.distance(Point(point)), 1)

    def test_inset_obeys_line_layer_opacity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'stroke.png'
            Image.new('RGBA',(6,4),'white').save(path)
            layer = dict(name='line',left=2,top=2,file=str(path),layer_opacity=128)
            layers = [dict(name='纸面',children=[rectangle('base',0,0,10,10,'204060')]),
                      dict(name='lines',children=[layer])]
            image = composite_region(layers,(0,0,10,10),2)
            self.assertEqual(image.getpixel((1,1)), (32,64,96,255))
            self.assertEqual(image.getpixel((8,8)), (144,160,176,255))


class SuppliedLawnTests(unittest.TestCase):
    def test_source_crop_and_mask_follow_surface_priority_and_compose_to_an_inset(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            materials = {}
            for key in ('main', 'quiet', 'shared'):
                path = base/(key+'.png')
                plane = np.arange(96*48,dtype=np.uint16).reshape(48,96)
                pixels = np.stack((plane%255, (plane//7)%255, (plane//13)%255),axis=-1).astype(np.uint8)
                if key=='quiet':
                    pixels = 255-pixels
                if key=='shared':
                    pixels = np.roll(pixels, 11, axis=0)
                Image.fromarray(pixels).save(path)
                materials[key] = {'file':path.name, 'sha256':file_hash(path)}
            cat = dict(directory='.',materials=materials,reference=['main','quiet'],reference_base='shared',
                       profiles={'soft':['quiet','main']})
            (base/'catalog.json').write_text(json.dumps(cat),'utf8')
            cfg = dict(map_frame=[0,0,400,100],dpi=254,scale=1000,source_px_per_m=5,
                source_origin_px=[-100,30],map_offset=[7,-4],presentation={
                'use_lawn_overlay':True,'focus':{'primary_beds':['L'], 'backdrop_beds':['B']},
                'lawn_overlay':{'catalog':'catalog.json','tile_width_m':9.6,'anchor_cad_m':[14,3],'exclude_fields':['P']}},
                training={'profile':'soft', 'library_root':'.','surfaces':[
                    {'groups':['fields'],'palette_role':'lawn'},
                    {'groups':['fields'],'ids':['R'],'palette_role':'stone'}]})
            def face(name,x,y,w,h):
                return rectangle(name,x,y,w,h,'86A871')
            lawn = face('L 主景',4,6,58,60)
            lawn['loops'] += face('孔洞',12,12,5,6)['loops']
            fields = [lawn,face('B 背景',66,6,42,60),face('R 园路',26,0,4,80),face('F 远景',310,6,40,60)]
            planting = face('植床',35,22,5,16)
            pit = face('树池',44,30,8,8)
            fields.append(face('P 回环树池',80,22,8,8))
            domains = effect_domains(cfg,dict(fields=fields,planting=[planting],planter_rims=[pit]))
            for named in (False,True):
                cfg['presentation']['named_style'] = named
                turf,layers = prepare_lawn_layers(cfg,domains,(54,33),49,base/'brief.json',base)
                self.assertEqual([r['bed'] for r in layers], ['L 主景','B 背景'])
                selected = cat['profiles']['soft'] if named else cat['reference']
                for row,key,opacity in zip([turf,*layers],[selected[1] if named else 'shared',*selected],(71,66,36)):
                    self.assertEqual(Path(row['texture_source']).stem,key)
                    self.assertEqual(row['blend_mode'],'overlay')
                    self.assertEqual(row['layer_opacity'],opacity)
                    with Image.open(row['file']) as crop, Image.open(row['texture_source']) as source:
                        self.assertEqual(row['texture_grid']['origin_px'],[-53,26])
                        self.assertEqual(row['texture_grid']['width_px'],96)
                        for u,v in ((0,0),(crop.width//2,crop.height//3),(crop.width-1,crop.height-1)):
                            xx=(row['left']+u+53)%192
                            yy=(row['top']+v-26)%96
                            self.assertEqual(crop.getpixel((u,v)),source.getpixel((min(xx,191-xx),min(yy,95-yy))))
                with Image.open(turf['mask_file']) as mask:
                    def turf_pixel(x,y):
                        return mask.getpixel((x-turf['left'],y-turf['top']))
                    self.assertEqual(turf_pixel(322,30),255)
                    for world in ((14,14),(28,27),(38,27),(48,33),(83,26),(130,35)):
                        self.assertEqual(turf_pixel(*world),0)
                main = layers[0]
                with Image.open(main['mask_file']) as mask:
                    def alpha(x,y):
                        return mask.getpixel((x-main['left'],y-main['top']))
                    for world in ((14,14),(26,27),(30,28),(38,27),(48,33)):
                        self.assertEqual(alpha(*world),0)
                    self.assertGreater(alpha(22,30),16)
                stack = [dict(name='纸面',children=[face('底色',0,0,140,80)]),
                         dict(name='底纹',children=[turf]),dict(name='叠加',children=layers)]
                inset = composite_region(stack,(0,0,140,80),1)
                self.assertEqual(inset.getpixel((27,30)),(134,168,113,255))
                self.assertNotEqual(inset.getpixel((22,30)),(134,168,113,255))
            (base/'quiet.png').write_bytes(b'changed source')
            with self.assertRaisesRegex(ValueError, 'texture changed'):
                prepare_lawn_layers(cfg,domains,(54,33),49,base/'brief.json',base)

    def test_grid_survives_sheet_crop_pan_and_print_scale_changes(self):
        tile = Image.fromarray(np.arange(60,dtype=np.uint8).reshape(6,10))
        origin = (9,-2)
        full = texture_window(tile,(-12,-8,29,23),origin)
        small = texture_window(tile,(4,-1,19,18),origin)
        self.assertIsNone(ImageChops.difference(small,full.crop((16,7,31,26))).getbbox())
        panned = texture_window(tile,(11,-5,26,14),(16,-6))
        self.assertIsNone(ImageChops.difference(small,panned).getbbox())
        cfg=dict(dpi=254, scale=1000, source_px_per_m=5, source_origin_px=[-100,30],map_offset=[7,-4],
                 presentation={'lawn_overlay':{'tile_width_m':4,'anchor_cad_m':[14,3]}})
        self.assertEqual(lawn_grid(cfg)['width_px'],40)
        cfg['scale']=500
        self.assertEqual(lawn_grid(cfg)['width_px'],80)
        self.assertEqual(lawn_grid(cfg)['origin_px'],[-113,56])
        cfg['presentation']['lawn_overlay']['tile_width_m']=0
        with self.assertRaises(ValueError):
            lawn_grid(cfg)

    def test_fully_excluded_fields_create_no_lawn_layer(self):
        same = rectangle('S',2,3,20,12,'808080')
        self.assertEqual(prepare_lawn_layers({'map_frame':[0,0,30,20]},
                         {'lawn':([same],[same])},None,10,None,None), (None,[]))

    def test_overlay_formula_uses_different_branches_for_light_and_dark_base(self):
        canvas = Image.new('RGB',(3,1),(64,192,128))
        texture = Image.new('RGB',(3,1),(200,32,64))
        mask = Image.frombytes('L',(3,1),bytes([255,128,0]))
        overlay_crop(canvas,texture,mask,255,(0,0))
        expected = [(100,145,65),(82,168,96),(64,192,128)]
        np.testing.assert_allclose(np.asarray(canvas)[0],expected,atol=1)

    def test_supplied_lawn_does_not_replace_an_explicit_case(self):
        brief = SKILL/'references/xincheng-print.json'
        base = json.loads(brief.read_text('utf8'))
        base['presentation'].pop('surface_method')
        self.assertTrue(bind_board_case(base,None,None))
        explicit = json.loads(brief.read_text('utf8'))
        explicit['training']['asset_case'] = 'one'
        self.assertFalse(bind_board_case(explicit,None,None))
        self.assertTrue(any(s.get('case_role') for s in explicit['training']['surfaces']))


class ReferenceDetailTests(unittest.TestCase):
    def test_paving_edge_respects_holes_and_overlying_cad_paving(self):
        face=rectangle('P _USER',8,8,68,45,'999999')
        face['loops']+=rectangle('hole',28,20,12,15,'FFFFFF')['loops']
        overlay=rectangle('Q 300X600',43,0,15,62,'AAAAAA')
        with tempfile.TemporaryDirectory() as temp:
            row=stone_edge(face,walk_barriers(face,dict(paving=[face,overlay])),[0,0,90,65],8,Path(temp))
            with Image.open(row['file']) as image:
                board=Image.new('L',(90,65))
                board.paste(image.getchannel('A'),(row['left'],row['top']))
                for area in ((28,20,40,35),(43,0,59,62),(16,18,20,23)):
                    self.assertIsNone(board.crop(area).getbbox())
                self.assertIsNotNone(board.crop((12,8,38,12)).getbbox())
            with self.assertRaisesRegex(ValueError,'presentation paving'):
                stone_edge(overlay,[],[0,0,90,65],8,Path(temp))

    def test_bank_follows_land_and_avoids_water_holes_and_artificial_frame(self):
        water=rectangle('A water',0,0,200,72,'809B98')
        water['loops']+=rectangle('opening',84,53,9,15,'AAAAAA')['loops']
        land=rectangle('site',0,66,200,60,'888888')
        with tempfile.TemporaryDirectory() as temp:
            row=bank_wash(water,[land],[0,0,200,120],4,Path(temp))
            board=Image.new('L',(200,120))
            with Image.open(row['file']) as image:
                board.paste(image.getchannel('A'),(row['left'],row['top']))
            self.assertIsNotNone(board.crop((30,57,78,66)).getbbox())
            for area in ((84,53,94,67),(0,0,200,24),(0,66,200,120),(0,0,1,120)):
                self.assertIsNone(board.crop(area).getbbox())

    def test_whole_figure_checks_a_hole_even_when_center_is_on_paving(self):
        face=rectangle('P _USER',0,0,100,70,'999999')
        face['loops']+=rectangle('hole',32,28,15,15,'FFFFFF')['loops']
        stamp=Image.new('RGBA',(8,8),(40,50,40,255))
        cfg=dict(dpi=25.4,scale=1000,source_px_per_m=1,map_offset=[0,0],map_frame=[0,0,100,70])
        spec=dict(file='source.psd',source_sha256='abc',layer_id=1,crops={'single':[0,0,8,8]},
                  placements=[['P',[30,32],'single',8,0]])
        with tempfile.TemporaryDirectory() as temp, patch('reference_details.figure_cutouts',return_value=({'single':stamp},156)):
            with self.assertRaisesRegex(ValueError,'crosses'):
                place_figures(spec,Path(temp),cfg,dict(paving=[face]),[],[],Path(temp))
            spec['placements'][0][1]=[17,32]
            rows,_=place_figures(spec,Path(temp),cfg,dict(paving=[face]),[],[],Path(temp))
            self.assertEqual((rows[0]['left'],rows[0]['top'],rows[0]['layer_opacity']),(13,28,156))

    def test_original_transparent_png_rejects_replacement_and_opaque_background(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'tree.png'
            image=Image.new('RGBA',(8,8))
            image.paste((28,96,55,255),(1,1,7,7))
            image.save(path)
            row=dict(id='T',source_kind='transparent_png',source=str(path),file=str(path),
                     size_px=[8,8],source_sha256=file_hash(path),png_sha256=file_hash(path))
            self.assertEqual(read_source_layers([row],check_pixels=True),{'T':255})
            Image.new('RGBA',(8,8),'green').save(path)
            with self.assertRaisesRegex(ValueError,'changed'):
                read_source_layers([row])
            row['source_sha256']=row['png_sha256']=file_hash(path)
            with self.assertRaisesRegex(ValueError,'transparent'):
                read_source_layers([row])


class ReferenceMaterialTests(unittest.TestCase):
    def test_water_grain_crop_shares_coordinates_and_preserves_different_source_tones(self):
        noise = np.random.default_rng(73).integers(0,256,(105,90),dtype=np.uint8)
        stamp = Image.fromarray(noise)
        full = water_grain_field(stamp,53,(-10,-5,130,90),(2,-6))
        part = water_grain_field(stamp,53,(20,15,80,65),(2,-6))
        self.assertIsNone(ImageChops.difference(part,full.crop((30,20,90,70))).getbbox())
        self.assertLess(part.getextrema()[0],120)
        self.assertGreater(part.getextrema()[1],136)
        flat = water_grain_field(Image.new('L',stamp.size,156),53,(0,0,16,16),(0,0))
        self.assertEqual(flat.getextrema(),(128,128))

    def test_material_review_uses_registered_source_coordinates_and_verified_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            ref,preview=folder/'reference.png',folder/'board.png'
            Image.new('RGB',(320,280),(40,95,60)).save(ref)
            board=Image.new('RGB',(300,260),'white')
            board.paste((47,90,64),(124,146,140,162))
            board.save(preview)
            registration=dict(source_to_sheet=[2,12,14],library={'references':[
                dict(role='用户指定风格',file=str(ref),sha256=file_hash(ref))]},
                presentation={'reference_review':{'scale':.5,'samples':{'lawn':
                    dict(label='草坪',reference_xy=[160,140],source_xy=[60,70],measure_px=16)}}})
            report=compare_materials(registration,preview,folder/'sheet.jpg')
            sample=report['samples']['lawn']
            self.assertEqual(sample['sheet_xy'],(132,154))
            self.assertEqual(sample['reference']['rgb_median'],[40,95,60])
            self.assertEqual(sample['board']['rgb_median'],[47,90,64])
            self.assertEqual(sample['board']['fine_contrast_rms'],0)
            self.assertTrue(Path(report['sheet']).is_file())
            Image.new('RGB',(320,280),'white').save(ref)
            with self.assertRaisesRegex(ValueError,'registered source'):
                compare_materials(registration,preview,folder/'sheet.jpg')


if __name__=='__main__':
    unittest.main()

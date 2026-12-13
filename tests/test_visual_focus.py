from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image, ImageChops

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from prepare_print_board import rectangle
from visual_focus import configure_hierarchy, hierarchy_layers, lawn_legend


class VisualFocus(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output=Path(self.temp.name)
        self.cfg=dict(map_frame=[0,0,360,180],dpi=72,sites='96AD68',solid='FAFAFA',paint=dict(dark=False),
                      presentation=dict(focus=dict(paving_ids=['A'],radius_m=40)),training=dict(surfaces=[
                          dict(groups=['fields'],palette_role='lawn',asset='turf'),
                          dict(groups=['fields'],palette_role='shade',asset='dark'),
                          dict(groups=['extra'],ids=['B'],palette_role='planting')]))
        site=rectangle('site',45,15,270,150,'555555')
        site['loops']+=rectangle('hole',150,80,15,20,'000000')['loops']
        self.geom=dict(site=[site],extra=[rectangle('B shrub',50,100,255,40,'336633'),
                                       rectangle('court',247,88,25,70,'565656')])
        self.domain=dict(lawn=([rectangle('F lawn',20,15,320,140,'356326')],self.geom['extra']))

    def render(self,center=(80,70)):
        configure_hierarchy(self.cfg,self.geom)
        layers,_=hierarchy_layers(self.cfg,self.geom,self.domain,center,40,self.output,True)
        self.items={item['role']:item for item in layers}
        masks={}
        for role,item in self.items.items():
            with Image.open(item.get('mask_file') or item['file']) as stamp:
                target=Image.new('L',(360,180))
                target.paste(stamp if stamp.mode=='L' else stamp.getchannel('A'),(item['left'],item['top']))
                masks[role]=target
        return masks

    def test_vegetation_follows_one_field_without_partition_seams(self):
        masks=self.render()
        for role in ('primary','backdrop'):
            self.assertEqual(masks[role].getpixel((80,70)),masks['crown_'+role].getpixel((80,70)))
            self.assertEqual(masks['shrub_'+role].getpixel((80,110)),masks['crown_'+role].getpixel((80,110)))
            self.assertEqual(masks[role].getpixel((80,110)),0)
            self.assertEqual(masks['shrub_'+role].getpixel((258,110)),0)
        self.assertEqual(self.cfg['training']['surfaces'][1]['asset'],'turf')
        self.domain['lawn'][0][:]=[rectangle('W west',20,15,106,140,'FFFFFF'),rectangle('E east',126,15,214,140,'000000')]
        divided=self.render()
        for role in masks:
            self.assertIsNone(ImageChops.difference(masks[role],divided[role]).getbbox())
        swapped=self.render((280,70))
        for prefix in ('','crown_','shrub_'):
            pos=(80,110) if prefix=='shrub_' else (80,70)
            self.assertGreater(masks[prefix+'primary'].getpixel(pos),swapped[prefix+'primary'].getpixel(pos))
            self.assertLess(masks[prefix+'backdrop'].getpixel(pos),swapped[prefix+'backdrop'].getpixel(pos))

    def test_outside_is_subtle_never_painted_inside_or_over_holes(self):
        masks=self.render()
        self.assertEqual(self.items['context']['layer_opacity'],51)
        self.assertGreater(masks['context'].getpixel((2,70)),masks['context'].getpixel((44,70)))
        self.assertEqual(masks['context'].getpixel((52,70)),0)
        for role in masks.keys()-{'context'}:
            self.assertEqual(masks[role].getpixel((152,90)),0)
            self.assertEqual(masks[role].getpixel((40,70)),0)
        self.cfg['presentation']['context_fade']=0
        self.assertNotIn('context',self.render())
        for value in (True,-.1,.31,float('nan')):
            self.cfg['presentation']['context_fade']=value
            with self.assertRaises(ValueError):
                self.render()

    def test_locks_and_missing_or_conflicting_anchors(self):
        self.cfg['paint']['locked_roles']=['planting']
        self.assertEqual(set(self.render()),{'primary','backdrop','context'})
        self.cfg['paint']['locked_roles']=['site_base']
        masks=self.render()
        self.assertIn('crown_primary',masks)
        self.assertNotIn('primary',masks)
        self.cfg['paint']['locked_roles']=[]
        self.cfg['presentation']['focus']={}
        self.assertEqual(set(self.render(None)),{'context'})
        for spec in (dict(primary_beds=['F'],backdrop_beds=['F']),dict(primary_beds=['missing'])):
            self.cfg['presentation']['focus']=spec
            with self.assertRaises(ValueError):
                self.render(None)

    def test_legend_and_secondary_subject_are_not_the_main_focus(self):
        self.cfg['presentation']['secondary_center']=(280,70)
        masks=self.render()
        self.assertLess(masks['primary'].getpixel((280,70)),masks['primary'].getpixel((80,70)))
        light=lawn_legend('阳光草坪','96AD68',self.items.values())
        deep=lawn_legend('林下草地','96AD68',self.items.values())
        self.assertGreater(int(light[1][2:4],16),int(deep[1][2:4],16))
        self.assertEqual(lawn_legend('球场','555555',self.items.values()),('球场','555555'))

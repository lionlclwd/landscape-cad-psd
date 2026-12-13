import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import landscape_transfer as engine


class SiteTransfer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.out = self.folder/'out.dxf'
        self.report = self.folder/'out.json'
        self.site = self.folder/'target.dxf'
        self.source = self.folder/'source.dxf'
        self.image = self.folder/'view.png'
        doc = ezdxf.new('R2013', units=4)
        model = doc.modelspace()
        frame = model.add_lwpolyline([(0,0),(25000,0),(25000,18000),(18000,25000),(0,25000)], close=True)
        building = model.add_lwpolyline([(0,0),(4000,0),(4000,5000),(0,5000)], close=True)
        doc.saveas(self.site)
        ref = ezdxf.new('R2013', units=6)
        piece = ref.modelspace().add_lwpolyline([(0,0,0),(8,0,0),(8,4,.25),(0,4,0)],format='xyb',close=True)
        self.center = ref.modelspace().add_lwpolyline([(0,0,-.3),(8,0,0)], format='xyb').dxf.handle
        ref.saveas(self.source)
        self.module = dict(name='口袋', source_axis_m=[[0,0],[8,0]], target_axis_m=[[15,6],[15,18]], fit='uniform',
                           items=[dict(id='绿地', role='bed', why='相同弧形', handle=piece.dxf.handle)])
        self.cfg = dict(target=dict(path='target.dxf',sha256=engine.digest(self.site),basis='闭合边界+建筑',boundary=frame.dxf.handle,
                                    exclude=[building.dxf.handle]), reference=dict(mode='cad', path='source.dxf',sha256=engine.digest(self.source)),
                        modules=[self.module], checks=[dict(name='树组下层',object='绿地',area_m=[[10,7],[14,7],[14,10],[10,10]])],pending=['标高'])

    def attempt(self):
        brief = self.folder/'job.json'
        brief.write_text(json.dumps(self.cfg, ensure_ascii=False), 'utf8')
        engine.transfer(brief,self.out,self.report)
        return json.loads(self.report.read_text('utf8'))

    def reject(self, message):
        with self.assertRaisesRegex(ValueError, message):
            self.attempt()
        self.assertFalse(self.out.exists())
        self.assertFalse(self.report.exists())

    def use_image(self):
        Image.new('RGB',(400,200),(70,132,111)).save(self.image)
        self.cfg['reference'] = dict(mode='image',path='view.png',sha256=engine.digest(self.image),view='perspective',
                                     regions={'路':dict(box=[.1,.1,.8,.9], seen='侧向直线',adapt='按通达重建')})
        self.cfg['modules'] = [dict(name='门厅',target_axis_m=[[6,10],[20,10]],items=[
            dict(id='路',role='path',why='连接入口',region='路',shape=dict(band=dict(axis_m=[[0,0],[14,0]],width_m=3)))])]
        self.cfg['checks'] = [dict(name='三米净宽',route_m=[[6,10],[20,10]],width_m=3)]

    def test_cross_units_rotation_and_no_overwrite(self):
        report = self.attempt()
        outline = report['items'][0]
        self.assertEqual(outline['basis']['ratio'],1.5)
        self.assertEqual(outline['vertices_m'][2],[9,18,.25])
        self.assertAlmostEqual(outline['area_m2']/outline['basis']['area_before_m2'],2.25,places=4)
        self.assertEqual(report['target_sha256'],engine.digest(self.site))
        self.assertEqual(report['source_sha256'],engine.digest(self.source))
        self.assertEqual(report['dxf_sha256'],engine.digest(self.out))
        with self.assertRaisesRegex(ValueError,'禁止覆盖'):
            self.attempt()

    def test_rigid(self):
        self.module['fit']='rigid'
        self.cfg['checks'][0]['area_m']=[[12,7],[14,7],[14,10]]
        self.assertEqual(self.attempt()['items'][0]['vertices_m'][2],[11,14,.25])

    def test_unverified_units_and_conflict(self):
        doc=ezdxf.readfile(self.site)
        doc.units=0
        doc.saveas(self.site)
        self.cfg['target']['sha256']=engine.digest(self.site)
        self.reject('单位未知')
        self.cfg['target'].update(unit_code=4,unit_basis='核标注，25000 对应 25m')
        self.cfg['reference'].update(unit_code=4,unit_basis='错误')
        self.reject('单位冲突')
        self.cfg['reference']['unit_code']=6
        self.assertEqual(self.attempt()['unit_m'],.001)

    def test_clashing_with_house_and_site(self):
        self.module['target_axis_m']=[[8,1],[8,13]]
        self.reject('侵入扣除区')
        self.module['target_axis_m']=[[12,15],[12,27]]
        self.reject('越界')

    def test_rebuild_center_preserves_new_width(self):
        self.module['items'][0].update(role='path',handle=self.center,rebuild_width_m=2.)
        self.cfg['checks']=[dict(name='弧道',object='绿地',area_m=[[13,11.8],[13.3,11.8],[13.3,12.2]])]
        item=self.attempt()['items'][0]
        points=np.array(item['vertices_m'])
        self.assertAlmostEqual(np.linalg.norm(points[0,:2]-points[3,:2]),2)
        self.assertAlmostEqual(points[0,2],-.3)
        self.assertAlmostEqual(item['basis']['chord_ratio'],1.5)

    def test_no_scaling_fixed_or_open_source(self):
        self.module['items'][0]['role']='path'
        self.reject('不允许缩放')
        self.module['items'][0]['handle']=self.center
        self.reject('开口')

    def test_do_not_ignore_bad_constraint_or_hash(self):
        self.cfg['target']['excludee']=[]
        self.reject('不支持')
        del self.cfg['target']['excludee']
        self.cfg['reference']['sha256']='stale'
        self.reject('版本已变')

    def test_reference_pixels_do_not_set_dimensions(self):
        self.use_image()
        report = self.attempt()
        self.assertEqual(report['reference']['regions']['路']['median_rgb'],[70,132,111])
        self.assertAlmostEqual(report['audit']['areas_m2']['path'],42)
        self.assertEqual(report['audit']['checks'][0]['uncovered_m2'],0)

    def test_no_invented_reference(self):
        self.use_image()
        self.cfg['modules'][0]['items'][0]['region']='背景'
        self.reject('缺可核图像区域')
        self.cfg['reference']['regions']['路']['box']=[0,.5,.2,1.3]
        self.reject('图像区域')

    def test_route_shortfall(self):
        self.use_image()
        self.cfg['checks'][0]['width_m']=3.01
        self.reject('净宽')

    def test_overlap_and_disconnected_deck(self):
        self.use_image()
        other = dict(id='台',role='deck',shape=dict(circle_m=[2,1,1]),why='停留')
        self.cfg['modules'][0]['items'].append(other)
        self.reject('面积重叠')
        other['shape']['circle_m']=[2,4,1]
        self.reject('悬空')

    def test_tree_needs_net_ground(self):
        plant = dict(id='树',role='tree',shape=dict(circle_m=[2,1,2.5]),root_radius_m=1.,why='遮荫')
        self.cfg['modules'].append(dict(name='树位',target_axis_m=[[0,0],[1,0]],items=[plant]))
        self.reject('根区')
        plant['shape']['circle_m']=[11,10,2.5]
        self.assertEqual(self.attempt()['audit']['trees'],1)

    def test_random_metric_bands(self):
        random = np.random.default_rng(1212)
        for _trial in range(150):
            base = random.uniform(-4000000,4000000,2)
            span, angle = random.uniform(7,110),random.uniform(-math.pi,math.pi)
            end = base + span*np.array([math.cos(angle),math.sin(angle)])
            width, rise = random.uniform(.6,5),random.uniform(-.45,.45)*span
            points=engine.band([base,end],width,rise)
            self.assertTrue(engine.region(points).is_valid)
            self.assertAlmostEqual(np.linalg.norm(points[0,:2]-points[3,:2]),width,places=6)
            self.assertAlmostEqual(points[0,2],-points[2,2])
            self.assertAlmostEqual(points[0,2],-2*rise/span)

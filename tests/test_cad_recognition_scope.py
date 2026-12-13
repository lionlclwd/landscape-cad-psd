import hashlib
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from cad_scope import frame_regions, tree_scope
from classify_landscape_cad import classify
from prepare_print_board import geometry
from recognize_sports_courts import recognize


def rectangle(space, length, width):
    return space.add_lwpolyline([(-length/2,-width/2),(length/2,-width/2),
                                (length/2,width/2),(-length/2,width/2)], close=True)


def badminton(doc, name='羽毛球场', with_lines=True):
    court = doc.blocks.new(name)
    rectangle(court,13.4,6.1)
    rectangle(court,13.32,6.02)
    rectangle(court,12.4,5.08)
    if with_lines:
        for side in (-1,1):
            for offset in (1.83,5.44):
                court.add_line((side*offset,-2.54),(side*offset,2.54))
            court.add_line((-6.2,side*2.08),(6.2,side*2.08))
            court.add_line((side*1.83,0),(side*6.2,0))
    return court


class CadRecognitionScopeTests(unittest.TestCase):
    def setUp(self):
        self.doc = ezdxf.new('R2010')
        self.doc.units = 6
        self.space = self.doc.modelspace()

    def test_rotated_nested_double_lines_keep_one_result_per_occurrence(self):
        badminton(self.doc)
        assembly = self.doc.blocks.new('组合')
        assembly.add_blockref('羽毛球场',(0,0),dxfattribs={'rotation':31})
        first = self.space.add_blockref('组合',(21,13),dxfattribs={'rotation':17})
        second = self.space.add_blockref('组合',(41,13),dxfattribs={'rotation':-21})
        report = recognize(self.doc)
        self.assertEqual(report['count'],2)
        self.assertEqual(len(report['review_candidates']),0)
        self.assertEqual({item['playing_area']['ids'][0].split('/')[0] for item in report['courts']},
                         {first.dxf.handle,second.dxf.handle})
        for item in report['courts']:
            self.assertEqual(item['status'],'identified_schematic')
            self.assertEqual(item['playing_area']['dimensions_m'],[13.4,6.1])
            self.assertEqual(item['recommended_palette']['sport'],'badminton')

    def test_name_without_markings_or_wrong_family_never_confirms(self):
        badminton(self.doc,with_lines=False)
        badminton(self.doc,'匹克球场')
        self.space.add_blockref('羽毛球场',(0,0))
        self.space.add_blockref('匹克球场',(40,0))
        self.assertEqual(recognize(self.doc)['count'],0)

    def test_conflicting_spatial_label_and_hidden_insert(self):
        badminton(self.doc)
        self.doc.layers.new('closed').off()
        self.space.add_blockref('羽毛球场',(10,0))
        self.space.add_text('匹克球场',dxfattribs={'insert':(10,0)})
        self.space.add_blockref('羽毛球场',(50,0),dxfattribs={'layer':'closed'})
        self.assertEqual(recognize(self.doc)['count'],0)

    def test_basketball_training_area_needs_both_rim_and_throw_arcs(self):
        court=self.doc.blocks.new('篮球场')
        rectangle(court,10.4,8.5)
        rectangle(court,4,3.2)
        court.add_arc((0,1),1.8,0,90)
        court.add_arc((0,1),1.8,90,180)
        self.space.add_blockref('篮球场',(11,9),dxfattribs={'rotation':18})
        self.assertEqual(recognize(self.doc)['count'],0)
        court.add_circle((0,-3.2),.22)
        report=recognize(self.doc)
        self.assertEqual([row['type'] for row in report['courts']],['basketball_practice'])
        self.assertEqual(report['courts'][0]['playing_area']['basis'],'marking_envelope')

    def test_duplicate_arcs_do_not_prove_a_practice_court(self):
        court=self.doc.blocks.new('篮球场')
        rectangle(court,10.4,8.5)
        rectangle(court,4,3.2)
        court.add_circle((0,-3.2),.22)
        for radius in (1.8,1.8,1.75):
            court.add_arc((0,1),radius,0,90)
        self.space.add_blockref('篮球场',(11,9),dxfattribs={'rotation':18})
        self.assertEqual(recognize(self.doc)['count'],0)

    def test_render_registration_keeps_frame_and_original_practice_arcs(self):
        boundary=rectangle(self.space,65,55)
        court=self.doc.blocks.new('篮球场')
        rectangle(court,10.4,8.5)
        rectangle(court,4,3.2)
        first=court.add_arc((0,1),1.8,0,90)
        court.add_arc((0,1),1.8,90,180)
        outside_center=court.add_arc((5.6,0),1.8,155,205)
        cap=court.add_line((2.4,1.5),(2.45,1.5))
        court.add_circle((0,-3.2),.22)
        placed=self.space.add_blockref('篮球场',(11,9),dxfattribs={'rotation':18})
        self.space.add_blockref('篮球场',(90,9))
        badminton(self.doc)
        self.space.add_blockref('羽毛球场',(-14,-8))
        source=dict(units='m',cad_to_pixel=[[1,0,0],[0,-1,0]],scope_to_frame=True,frame_handles=[boundary.dxf.handle],
                    objects=[],line_sources=[],trees=[])
        cfg=dict(dpi=25.4,scale=1000,map_offset=[0,0],line_styles={},map_frame=[-33,-28,33,28],control_dims=[])
        with tempfile.TemporaryDirectory() as folder:
            dxf=Path(folder)/'court.dxf'
            self.doc.saveas(dxf)
            shapes,_,_,_,_,_,registered=geometry(cfg,source,dxf)
            self.assertEqual(len(registered),2)
            self.assertEqual([face['sport'] for face in shapes['court_base']],['badminton_schematic'])
            practice=next(item for item in registered if item['sport_key']=='basketball_practice')
            self.assertEqual(list(practice['source_ids']),[placed.dxf.handle])
            self.assertIn([placed.dxf.handle+'/'+outside_center.dxf.handle],[item['chain'] for item in practice['paths']])
            self.assertIn([placed.dxf.handle+'/'+cap.dxf.handle],[item['chain'] for item in practice['paths']])
            path=next(item['points'] for item in practice['paths'] if item['chain']==[placed.dxf.handle+'/'+first.dxf.handle])
            arc=next(entity for entity in placed.virtual_entities() if entity.dxftype()=='ARC')
            self.assertGreater(len(path),4)
            for pixel,original in [(path[0],arc.start_point),(path[-1],arc.end_point)]:
                self.assertAlmostEqual(pixel[0],original.x,places=3)
                self.assertAlmostEqual(pixel[1],-original.y,places=3)
            with self.assertRaisesRegex(ValueError,'Missing reviewed frame'):
                geometry(cfg,dict(source,frame_handles=[]),dxf)

    def test_nonrectangular_frame_excludes_corner_and_other_layout(self):
        boundary=self.space.add_lwpolyline([(0,0),(70,0),(70,25),(25,25),(25,48),(0,48)],close=True)
        badminton(self.doc)
        for position in [(12,11),(46,37),(88,0)]:
            self.space.add_blockref('羽毛球场',position)
        report=recognize(self.doc,frame_handles=[boundary.dxf.handle])
        self.assertEqual(report['count'],1)
        self.assertAlmostEqual(min(pt[0] for pt in report['courts'][0]['playing_area']['corners_m']),5.3)

    def test_duplicate_painted_edges_do_not_collapse_adjacent_courts(self):
        for center in (0,24):
            for delta in (0,.05):
                boundary=rectangle(self.space,18-delta,9-delta)
                boundary.translate(center,0,0)
            for offset in (-3,0,3):
                self.space.add_line((center+offset,-4.5),(center+offset,4.5))
        result=recognize(self.doc)
        self.assertEqual([item['type'] for item in result['courts']],['volleyball','volleyball'])
        self.assertTrue(all(item['coincident_frames'] for item in result['courts']))

    def test_missing_mapping_flags_scale_without_promoting_a_guess(self):
        self.doc.units=4
        badminton(self.doc)
        self.space.add_blockref('羽毛球场',(80,26),dxfattribs={'rotation':51})
        with tempfile.TemporaryDirectory() as temp:
            dxf=Path(temp)/'model.dxf'
            self.doc.saveas(dxf)
            result=classify(dxf)['classification']['sports_courts']
            self.assertEqual(result['scan_status'],'check_units')
            self.assertEqual(result['count'],0)
            self.assertEqual(result['effective_unit'],'mm')
            self.assertEqual(list(result['unit_review']['candidates']),['m'])

    def test_unit_hint_follows_nested_array_occurrences(self):
        self.doc.units=4
        badminton(self.doc)
        assembly=self.doc.blocks.new('组合')
        assembly.add_blockref('羽毛球场',(0,0),dxfattribs={'rotation':19})
        self.space.add_blockref('组合',(80,26),dxfattribs={'column_count':2,'column_spacing':34,'rotation':22})
        with tempfile.TemporaryDirectory() as temp:
            dxf=Path(temp)/'model.dxf'
            self.doc.saveas(dxf)
            result=classify(dxf)['classification']['sports_courts']
            self.assertEqual((result['scan_status'],result['count']),('check_units',0))
            hints=result['unit_review']['candidates']['m']
            self.assertEqual(len({hint['handle'] for hint in hints}),2)
        self.assertEqual(recognize(self.doc,unit='m')['count'],2)

    def test_tree_center_scope_handles_holes_in_bbox_duplicates_and_visibility(self):
        boundary=self.space.add_lwpolyline([(0,0),(25,0),(0,25)],close=True)
        self.doc.layers.new('乔木')
        self.doc.layers.new('旧乔木').freeze()
        for center in [(1,1),(12,12),(15,15),(12,12)]:
            self.space.add_circle(center,3,dxfattribs={'layer':'乔木'})
        self.space.add_circle((3,3),3,dxfattribs={'layer':'旧乔木'})
        self.space.add_circle((6,7),3)
        result=tree_scope(self.doc,[boundary.dxf.handle],['乔木','旧乔木'],1)
        self.assertEqual(result['count'],2)
        self.assertEqual([len(result[key]) for key in ('outside','duplicate_centers','excluded')],[1,1,1])

    def test_curved_hectometric_frame_area_is_independent_of_polygon_sampling(self):
        for sign in (-1,1):
            with self.subTest(sign=sign):
                frame=self.space.add_lwpolyline([(0,0,sign),(200000,0,sign)],format='xyb',close=True)
                frame.translate(336000000,59700000,0)
                areas={}
                region,=frame_regions(self.doc,[frame.dxf.handle],.001,areas=areas)
                self.assertAlmostEqual(areas[frame.dxf.handle],math.pi*100**2,places=7)
                self.assertLess(abs(region.area-areas[frame.dxf.handle]),.5)
                self.assertAlmostEqual(region.centroid.x,336100,places=5)
                self.assertAlmostEqual(region.centroid.y,59700,places=5)

    def project(self,folder):
        badminton(self.doc)
        self.space.add_blockref('羽毛球场',(0,0))
        frame=rectangle(self.space,42,30)
        expected={}
        for endpoint,length in [((40,0),40),((0,18),18)]:
            dim=self.space.add_aligned_dim((0,0),endpoint,distance=1).dimension
            dim.dxf.actual_measurement=length
            expected[dim.dxf.handle]=length
        dxf=Path(folder)/'model.dxf'
        self.doc.saveas(dxf)
        config=dict(frame_handles=[frame.dxf.handle],dimension_handles=list(expected),scope_to_frame=True,
                    expected_dimensions=expected,units='m',units_basis='已复核模型范围与现场尺寸，单位为米',
                    source_dxf_sha256=hashlib.sha256(dxf.read_bytes()).hexdigest())
        return dxf,Path(folder)/'mapping.json',config

    def test_mapping_must_be_verified_before_overriding_header(self):
        self.doc.units=4
        with tempfile.TemporaryDirectory() as temp:
            dxf,mapping,config=self.project(temp)
            mapping.write_text(json.dumps(config),encoding='utf-8')
            result=classify(dxf,mapping)['classification']['sports_courts']
            self.assertEqual((result['count'],result['effective_unit'],result['unit_conflict']),(1,'m',True))
            config['source_dxf_sha256']='0'*64
            mapping.write_text(json.dumps(config),encoding='utf-8')
            failed=classify(dxf,mapping)
            self.assertEqual(failed['source_geometry_calibration']['status'],'verification_failed')
            self.assertEqual(failed['classification']['sports_courts']['count'],0)
            self.assertEqual(failed['classification']['sports_courts']['scan_status'],'invalid_mapping')

    def test_invalid_scope_never_falls_back_to_the_whole_drawing(self):
        crossed=self.space.add_lwpolyline([(-20,10),(20,-10),(20,10),(-20,-10)],close=True)
        with tempfile.TemporaryDirectory() as temp:
            dxf,mapping,config=self.project(temp)
            self.assertEqual(classify(dxf)['classification']['sports_courts']['count'],1)
            for handles in ([],['FFFFF'],[crossed.dxf.handle]):
                with self.subTest(handles=handles):
                    mapping.write_text(json.dumps(dict(config,frame_handles=handles)),encoding='utf-8')
                    report=classify(dxf,mapping)
                    result=report['classification']['sports_courts']
                    self.assertEqual((result['scan_status'],result['count']),('invalid_mapping',0))
                    self.assertIsNone(report['mapped_tree_scope'])

    def test_unproven_units_and_repeated_controls_are_rejected(self):
        self.doc.units=4
        duplicate=self.space.add_aligned_dim((40,0),(0,0),distance=2).dimension
        duplicate.dxf.actual_measurement=40
        with tempfile.TemporaryDirectory() as temp:
            dxf,mapping,config=self.project(temp)
            first=config['dimension_handles'][0]
            repeated={first:40,duplicate.dxf.handle:40}
            for change in [dict(units_basis=' '),dict(source_dxf_sha256=None),dict(dimension_handles=[first]),
                           dict(expected_dimensions=repeated,dimension_handles=list(repeated)),dict(units='unsupported')]:
                with self.subTest(change=change):
                    mapping.write_text(json.dumps(dict(config,**change)),encoding='utf-8')
                    result=classify(dxf,mapping)['classification']['sports_courts']
                    self.assertEqual((result['scan_status'],result['count']),('invalid_mapping',0))

    def test_missing_explicit_mapping_never_uses_an_implicit_mapping(self):
        with tempfile.TemporaryDirectory() as temp:
            dxf,mapping,config=self.project(temp)
            (dxf.parent/'项目映射.json').write_text(json.dumps(config),encoding='utf-8')
            with self.assertRaises(FileNotFoundError):
                classify(dxf,mapping)

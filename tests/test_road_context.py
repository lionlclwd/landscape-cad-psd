from copy import deepcopy
from pathlib import Path
import sys
import unittest

from shapely.geometry import Point, box

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from planting_design import ring_shape, shape_loops
from road_context import build_road_context


class RoadContextTest(unittest.TestCase):
    def setUp(self):
        self.traces=dict(NW1=[(-5,17),(17,17)],NW2=[(17.009,17),(17,-5)],NE=[(23,-5),(23,17),(45,17)],
            SE=[(45,23),(23,23),(23,45)],SW=[(17,45),(17,23),(-5,23)],
            EW=[(-5,20),(45,20)],NS=[(20,-5),(20,45)],survey=[(-5,18),(45,18)])
        self.spec=dict(edges=["NW1","NW2","NE","SE","SW"],survey=["survey"],max_axis_offset_m=5,color="BFCBC9",
            roads=[dict(name="横路",axes=["EW"],label_m=[6,20]),dict(name="纵路",axes=["NS"],label_m=[20,35])])

    def test_intersection_cutouts_and_measured_lines(self):
        protected=dict(site=[dict(loops=shape_loops(box(17,5,23,10)))],
                       water_context=[dict(loops=shape_loops(box(27,17,30,20)))])
        layers,report=build_road_context(self.spec,self.traces,tuple,(0,0,40,40),1,protected)
        surface=ring_shape(layers["road_context"][0]["loops"])
        self.assertAlmostEqual(report["network_m2"],444,places=3)
        self.assertAlmostEqual(surface.area,405,places=3)
        self.assertTrue(surface.covers(Point(20,20)))
        self.assertFalse(surface.covers(Point(20,7)))
        self.assertFalse(surface.covers(Point(28,18)))
        self.assertTrue(surface.covers(ring_shape(layers["road_survey"][0]["loops"])))
        self.assertEqual([path["name"] for path in report["paths"]],["Road_axis_EW","Road_axis_NS"])

    def test_open_edges_and_misplaced_label_fail_closed(self):
        spec=deepcopy(self.spec)
        spec["edges"].remove("NW2")
        with self.assertRaisesRegex(ValueError,"corridor"):
            build_road_context(spec,self.traces,tuple,(0,0,40,40),1,{})
        self.spec["roads"][0]["label_m"]=[8,8]
        with self.assertRaisesRegex(ValueError,"label"):
            build_road_context(self.spec,self.traces,tuple,(0,0,40,40),1,{})

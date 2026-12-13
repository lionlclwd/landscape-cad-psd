from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from cad_tree_composition import planting_form, prepare_stems, scale_feature_trees
from planting_design import tree_symbol_scale


class CadTreeComposition(unittest.TestCase):
    def test_schematic_circles_do_not_size_the_array(self):
        points=[(20,20),(26,20),(20,28),(26,28)]
        stems=[dict(handle=str(index),center=point,r=90+index) for index,point in enumerate(points)]
        spec=dict(rows=[dict(id="铺装中段",species="银杏",grid=[["0","1"],["2","3"]])],season="autumn")
        first=deepcopy(stems)
        second=[dict(row,r=.4) for row in stems]
        for sample in (first,second):
            prepare_stems(sample,{}, {},spec,None,1)
            self.assertEqual([row["center"] for row in sample],points)
            self.assertEqual({(row["planting_form"],row["species"],row["leaf_habit"],row["foliage_role"])
                              for row in sample},{("树阵","银杏","落叶","gold")})
            self.assertEqual({row["crown_m"] for row in sample},{5.5})
            self.assertEqual({row["r"] for row in sample},{2.75})
        self.assertNotEqual(first[0]["cad_radius_px"],second[0]["cad_radius_px"])
        with self.assertRaisesRegex(ValueError,"array"):
            distorted=deepcopy(stems)
            distorted[-1]["center"]=(50,21)
            prepare_stems(distorted,{}, {},spec,None,1)

    def test_survey_and_project_grade_take_priority(self):
        species="庭院项目树"
        stock=dict(label="项目A档",source="本项目苗木表第2行",crown_m=[3.5,4.0],height_m=[5,6])
        spec=dict(stock_basis="project",stock={species:stock},species={species:dict(habit="常绿",green="deep")})
        rows=[dict(handle="A",center=[0,0],r=20,species=species),
              dict(handle="B",center=[15,0],r=20,species=species,measured_crown_m=6.2,measurement_source="实测清册B")]
        prepare_stems(rows,{}, {},spec,None,1)
        self.assertEqual([row["crown_m"] for row in rows],[4,6.2])
        self.assertEqual([row["species_basis"] for row in rows],[stock["source"],"实测清册B"])
        self.assertEqual([row["leaf_habit"] for row in rows],["常绿","常绿"])

    def test_woodland_belt_and_street_row_use_different_geometry(self):
        self.assertEqual(planting_form([[0,0],[5,0],[10,0],[15,0]],"遮蔽绿带"),"列植")
        self.assertEqual(planting_form([[0,0],[3,4],[7,1],[11,5],[15,0],[19,3],[24,1]],"遮蔽绿带"),"林带")

    def test_feature_priority_clearances_and_real_stock(self):
        rows=[dict(handle=key,center=point,species="朴树",r=2,crown_m=4,planting_form=form)
              for key,point,form in [("S",(25.6,20),"孤植"),("M",(20,20),"孤植"),("W",(50,50),"孤植"),
                                      ("E",(98,80),"孤植"),("F",(80,40),"孤植"),("A",(65,20),"树阵")]]
        spec={"stems":{"M":{"role":"主景树"}}}
        geometry={"walls":[{"loops":[[(52.4,45),(56,45),(56,55),(52.4,55)]]}]}
        original=deepcopy(rows)
        scale_feature_trees(rows,spec,None,geometry,(0,0,100,100),1)
        self.assertEqual([row["symbol_scale"] for row in rows],[1.1,1.6,1.1,1,1.3,1])
        self.assertTrue(all(row[field]==before[field] for row,before in zip(rows,original)
                            for field in ("r","crown_m","center","planting_form")))
        spec["crown_display_scale"]={"trees":{"M":1.12,"S":1.08}}
        settings={"crown_display_scale":{"species":{"朴树":.95},"trees":{"S":.92}}}
        scale_feature_trees(rows,spec,settings,geometry,(0,0,100,100),1)
        self.assertEqual([tree_symbol_scale(settings,row) for row in rows],[.92,1.12,.95,.95,.95,.95])

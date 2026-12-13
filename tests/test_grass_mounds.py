import math
from pathlib import Path
import sys
import unittest

import ezdxf
import numpy as np
from shapely.geometry import LineString

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from grass_mounds import drawing_mounds, mound_lighting, mound_record, nested_mounds


def contour(radius):
    angles=[math.tau*index/48 for index in range(48)]
    points=[(radius*1.6*math.cos(angle),radius*math.sin(angle)*(1+.16*math.cos(angle))) for angle in angles]
    return points+[points[0]]


class GrassMounds(unittest.TestCase):
    def test_broken_arcs_form_four_levels_not_four_separate_lawns(self):
        pieces=[]
        for index in range(4):
            points=contour(6-index)
            pieces.append((str(index)+'a',LineString(points[:25])))
            pieces.append((str(index)+'b',LineString([(points[24][0],-.14),*points[25:]])))
        mound,=nested_mounds(pieces)
        report=mound_record('yyydx',mound)
        self.assertEqual(report['level_count'],4)
        self.assertEqual([row['handles'] for row in report['contours']],[[f'{index}a',f'{index}b'] for index in range(4)])
        self.assertIsNone(report['elevation_m'])
        self.assertAlmostEqual(report['contours'][0]['max_join_m'],.14)
        self.assertFalse(nested_mounds(pieces[:4]))

    def test_no_promotions_of_tracks_circles_open_paths_or_stairs(self):
        circles=[(str(index),LineString([(index*math.cos(theta),index*math.sin(theta)) for theta in np.linspace(0,math.tau,49)]+[(index,0)])) for index in range(3,7)]
        self.assertFalse(nested_mounds(circles))
        self.assertFalse(nested_mounds([(str(index),LineString(contour(index)[:-8])) for index in range(3,7)]))
        self.assertFalse(nested_mounds([(str(index),LineString([(0,index),(10,index)])) for index in range(8)]))
        doc=ezdxf.new()
        for layer in ('地形线-台阶','塑胶跑道','景观铺装','水池等高线','地形线-屋顶','等高线-测量','yyydx'):
            doc.layers.add(layer)
            for radius in (3,4,5):
                doc.modelspace().add_lwpolyline(contour(radius),close=True,dxfattribs={'layer':layer})
        doc.layers.get('yyydx').freeze()
        self.assertFalse(list(drawing_mounds(doc,1)))

    def test_metric_scope_and_light_follow_the_actual_contours(self):
        doc=ezdxf.new()
        doc.layers.add('草坡')
        frame=doc.modelspace().add_lwpolyline([(-12000,-12000),(-12000,12000),(12000,12000),(12000,-12000)],close=True)
        for offset in (0,50000):
            for radius in (6,4,2):
                doc.modelspace().add_lwpolyline([(east*1000+offset,north*1000) for east,north in contour(radius)],
                                                close=True,dxfattribs={'layer':'草坡'})
        self.assertEqual(len(list(drawing_mounds(doc,.001))),2)
        (layer,levels),=drawing_mounds(doc,.001,[frame.dxf.handle])
        self.assertEqual(layer,'草坡')
        rings=[[(east*10+110,north*10+70) for east,north in row['shape'].exterior.coords] for row in levels]
        sun,shade=mound_lighting(rings,(0,0,220,140),10)
        self.assertGreater(sun.getpixel((110,70)),sun.getpixel((5,70)))
        self.assertGreater(shade.getpixel((110,130)),shade.getpixel((110,10)))

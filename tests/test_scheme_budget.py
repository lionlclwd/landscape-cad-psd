import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from scheme_budget import reconcile, unique_fields


class SchemeBudgetTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / 'templates/scheme-budget.json').read_text('utf8'))

    def test_whole_project_and_zone_reconciliation(self):
        report = reconcile(self.config)
        self.assertEqual(report['status'], 'within_declared_scope')
        self.assertEqual(report['overall']['known_cny'], '27200.00')
        self.assertEqual(report['overall']['balance_cny'], '2800.00')
        self.assertEqual(report['overall']['cny_per_m2'], '272.00')
        self.assertEqual(report['categories'], {'硬景': '15200.00', '绿化': '12000.00'})
        self.config['zones']['门前']['limit_cny'] = 15000
        limited = reconcile(self.config)
        self.assertEqual(limited['status'], 'review')
        self.assertEqual(limited['zones']['门前']['balance_cny'], '-200.00')
        self.assertTrue(any('门前' in issue for issue in limited['issues']))

    def test_unknown_and_missing_do_not_become_zero(self):
        self.config['items'][0]['unit_cny'] = None
        self.config['items'][1]['source'] = ' '
        self.config['items'].pop()
        report = reconcile(self.config)
        self.assertEqual(report['status'], 'review')
        self.assertEqual(len(report['pending']), 3)
        self.assertIsNone(report['overall']['balance_cny'])
        self.assertIsNone(report['overall']['cny_per_m2'])
        self.assertTrue(any('漏项' in message for message in report['pending']))

    def test_no_approved_budget(self):
        self.config.pop('limit_cny')
        report = reconcile(self.config)
        self.assertEqual(report['status'], 'review')
        self.assertNotIn('balance_cny', report['overall'])

    def test_duplicate_and_wrong_zone_are_rejected(self):
        with self.assertRaises(ValueError):
            json.loads('{"门前":1,"门前":2}', object_pairs_hook=unique_fields)
        self.config['items'].append(self.config['items'][0])
        with self.assertRaisesRegex(ValueError, '重复计价'):
            reconcile(self.config)
        self.config['items'].pop()
        self.config['items'][0]['zone'] = '绿岛'
        with self.assertRaisesRegex(ValueError, '分区不符'):
            reconcile(self.config)
        self.config['zones']['绿岛']['required'].append('P01:铺装')
        with self.assertRaisesRegex(ValueError, 'ID 为空或重复'):
            reconcile(self.config)

    def test_count_and_invalid_amounts(self):
        for quantity in ('NaN', 'Infinity', -1, 0, 2.5):
            with self.subTest(quantity=quantity), self.assertRaises(ValueError):
                self.config['items'][0].update(unit='株', quantity=quantity, unit_cny=None)
                reconcile(self.config)

    def test_half_cent_rounds_per_line(self):
        self.config['items'][1].update(quantity='1.5', unit_cny='0.67')
        self.config['declared_cny'] = '26001.01'
        report = reconcile(self.config)
        self.assertEqual(report['overall']['known_cny'], '26001.01')
        self.assertEqual(report['issues'], [])

    def test_yuntu_page_76_declared_totals_are_not_line_sums(self):
        for rows, declared, total in [
            ([3098084, 889304, 1763952, 3292536, 484135, 404380, 1042143, 4665466], 16640000, 15640000),
            ([2798084, 889304, 1763952, 3292536, 484135, 404380, 842143, 4165466], 18640000, 14640000),
            ([300000, 500000, 150000, 250000, 50000, 100000, 100000, 940000], 2540000, 2390000),
            ([250000, 140000], 540000, 390000),
        ]:
            with self.subTest(declared=declared):
                report = reconcile(dict(basis='第76页复加', limit_cny=20000000, declared_cny=declared,
                    zones={'表内': {'required': [str(index) for index in range(len(rows))]}},
                    items=[dict(id=str(index), zone='表内', unit='项', category='分项', quantity=1,
                                unit_cny=cost, source='调整册第76页') for index, cost in enumerate(rows)]))
                self.assertEqual(report['overall']['known_cny'], f'{total}.00')
                self.assertEqual(report['status'], 'review')
                self.assertEqual(len(report['issues']), 1)
                self.assertIn(f'{total-declared}.00', report['issues'][0])


if __name__ == '__main__':
    unittest.main()

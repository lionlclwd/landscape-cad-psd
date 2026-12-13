import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from landscape_cost_system import estimate_project, reconcile_planting_takeoff


class LandscapeCostSystemTests(unittest.TestCase):
    def test_takeoff_counts_balls_separately_and_rejects_double_billing(self):
        report = estimate_project(zones=[dict(id='A', area_m2=100, tier='core_focus', scene='courtyard')],
                                  total_area_m2=100, budget_per_m2_cny=600, region='ningbo')
        rows = [dict(zone='A', id=key, code=key, grade='flagship', species=species, quantity=quantity, unit=unit)
                for key, species, quantity, unit in [('P1','马尼拉草',100,'m²'), ('N1','朴树',1,'株'), ('N2','海桐球',1,'株')]]
        measured = reconcile_planting_takeoff(report, rows)
        self.assertEqual(measured['zones'][0]['trees'], 1)
        self.assertEqual(measured['zones'][0]['balls'], 1)
        self.assertEqual(measured['status'], 'review')
        self.assertAlmostEqual(measured['cost_breakdown']['planting_direct_cny'],
                               sum(row['direct_cost_cny'] for row in measured['items']))
        for invalid in (rows + rows[:1], rows[1:], [*rows, dict(rows[1], id='N3', species='山茶')]):
            with self.assertRaises(ValueError):
                reconcile_planting_takeoff(report, invalid)

    def test_budget_and_capacity_reconcile(self):
        report = estimate_project(total_area_m2=1000, budget_per_m2_cny=240)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["budget"]["allocation_status"], "within_budget")
        self.assertEqual(sum(row["area_m2"] for row in report["zones"]), 1000.0)
        self.assertGreaterEqual(report["capacity"]["tree_count_recommended"], report["capacity"]["tree_count_min"])
        self.assertLessEqual(report["capacity"]["tree_count_recommended"], report["capacity"]["tree_count_max"])
        self.assertAlmostEqual(sum(report["budget"]["input_total_cny"] for _ in [0]), 240000.0)
        self.assertTrue(report["boq"])
        self.assertGreater(report["cost_breakdown"]["grand_total_cny"], 0)

    def test_under_floor_is_explicit_warning(self):
        report = estimate_project(total_area_m2=1000, total_budget_cny=50000)
        self.assertEqual(report["status"], "warning")
        self.assertEqual(report["budget"]["allocation_status"], "under_minimum_floor")
        self.assertTrue(any("最低覆绿保底线" in warning for warning in report["warnings"]))

    def test_zone_over_allocation_is_not_hidden(self):
        report = estimate_project(total_area_m2=1000, total_budget_cny=70850)
        self.assertEqual(report["status"], "warning")
        self.assertTrue(any("分区" in warning and "超分配额" in warning for warning in report["warnings"]))

    def test_requires_budget_and_rejects_conflict(self):
        with self.assertRaises(ValueError):
            estimate_project(total_area_m2=1000)
        with self.assertRaises(ValueError):
            estimate_project(total_area_m2=1000, total_budget_cny=100000, budget_per_m2_cny=100)

    def test_duplicate_zone_ids_are_rejected(self):
        with self.assertRaises(ValueError):
            estimate_project(
                total_budget_cny=100000,
                zones=[
                    {"id": "A", "area_m2": 100, "tier": "core_focus", "scene": "entrance"},
                    {"id": "A", "area_m2": 100, "tier": "general_support", "scene": "woodland"},
                ],
            )

    def test_custom_focus_zones_keep_area_and_species_totals(self):
        report = estimate_project(
            total_budget_cny=120000,
            zones=[
                {"id": "入口", "area_m2": 180, "tier": "core_focus", "scene": "entrance"},
                {"id": "林下", "area_m2": 320, "tier": "general_support", "scene": "woodland", "light": "shade"},
            ],
            project_type="public_park",
        )
        self.assertEqual(report["area_m2"], 500.0)
        self.assertIn("入口", report["focus_strategy"]["focus_zone_ids"])
        self.assertTrue(report["capacity"]["species_quantities"])


if __name__ == "__main__":
    unittest.main()

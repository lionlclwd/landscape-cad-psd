import json
from pathlib import Path
import sys
import unittest


SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
from verify_chinese_presets import EXPECTED_STYLES, audit_presets


class ChineseStylePresetTests(unittest.TestCase):
    def test_preset_is_evidence_linked_and_routes_from_skill(self):
        report = audit_presets(
            SKILL / "references" / "chinese-style-presets.json",
            SKILL / "references" / "landscape-case-study.json",
            SKILL / "SKILL.md",
        )
        self.assertEqual(report["status"], "ok", report["errors"])
        self.assertEqual(set(report["styles"]), EXPECTED_STYLES)
        self.assertGreaterEqual(report["evidence_count"], 20)

    def test_every_style_has_geometry_and_commercial_checks(self):
        data = json.loads((SKILL / "references" / "chinese-style-presets.json").read_text(encoding="utf-8"))
        for style in data["styles"]:
            with self.subTest(style=style["id"]):
                self.assertGreaterEqual(len(style["geometry"]["plan_objects"]), 3)
                self.assertGreaterEqual(len(style["geometry"]["cad_actions"]), 3)
                self.assertGreaterEqual(len(style["acceptance"]), 3)
                self.assertGreaterEqual(len(style["reject"]), 2)
        self.assertEqual(len(data["layer_contract"]), 9)
        self.assertTrue(data["commercial_gate"]["evidence"])
        self.assertTrue(data["commercial_gate"]["geometry"])
        self.assertTrue(data["commercial_gate"]["visual"])
        self.assertTrue(data["commercial_gate"]["delivery"])


if __name__ == "__main__":
    unittest.main()

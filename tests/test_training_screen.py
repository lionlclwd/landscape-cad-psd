from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import screen_landscape_training as screen


PROJECT_ROOT = Path(__file__).parents[2]
LABELS_PATH = PROJECT_ROOT / "验证结果" / "彩平训练集质量排查" / "review-labels.json"


@unittest.skipUnless((LABELS_PATH).is_file(), "Requires the optional project reference assets")
class TrainingScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.labels = json.loads(LABELS_PATH.read_text(encoding="utf-8"))["items"]
        cls.rows = {
            row["key"]: row
            for row in screen.audit_training_set(PROJECT_ROOT, LABELS_PATH)["items"]
        }

    def test_selected_reference_decisions_match_visual_review(self) -> None:
        expected = {
            "web:MOO-0de0f508082e": "primary_training_candidate",
            "web:MOO-39bc7afb48f0": "primary_training_candidate",
            "web:MOO-a8993f5ec025": "primary_training_candidate",
            "web:MOO-8799d08f6557": "monochrome_reference_only",
            "web:MOO-4e1704bf9852": "monochrome_reference_only",
            "web:MOO-956b166d21fa": "detail_reference_only",
            "review:review_0de0f508_240.jpg": "duplicate_reference_copy",
            "review:review_f30690bc.jpg": "exclude_from_style_training",
            "review:review_1d6ba136_92d.jpg": "visual_candidate_source_unverified",
            "psd:841963b1a18cab1798b29c72e086e69104156479b20bb2246978536431c27c85": "exclude_from_plan_training",
        }
        for key, disposition in expected.items():
            with self.subTest(key=key):
                self.assertEqual(disposition, self.rows[key]["disposition"])

    def test_source_hashes_and_visual_review_labels_are_consistent(self) -> None:
        for key, label in self.labels.items():
            with self.subTest(key=key):
                row = self.rows[key]
                self.assertEqual("reviewed", label["visual_review"])
                if key.startswith("review:"):
                    self.assertEqual(label["reviewed_image_sha256"], row["image_sha256_actual"])
                if row["image_sha256"]:
                    self.assertEqual(row["image_sha256"], row["image_sha256_actual"])

    def test_deliberately_pale_styles_are_not_rejected_for_low_saturation(self) -> None:
        keys = (
            "web:MOO-0de0f508082e",
            "web:MOO-39bc7afb48f0",
            "web:MOO-a8993f5ec025",
            "psd:f12d276f73e45b7d51abc13c9fac5fdf37e07c2d855b0df7d40e3bd125d9ec62",
        )
        for key in keys:
            with self.subTest(key=key):
                row = self.rows[key]
                self.assertNotEqual("exclude_from_style_training", row["disposition"])
                self.assertNotIn("very_low_render_legibility", row["quality_flags"])

    def test_feature_sampling_is_deterministic(self) -> None:
        path = PROJECT_ROOT / "分析成果" / "mooool案例库" / "verified-figures" / "MOO-a8993f5ec025.webp"
        self.assertEqual(screen.image_features(path), screen.image_features(path))

    def test_low_legibility_flag_requires_multiple_signals(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            blank = Path(temp_dir) / "blank.png"
            Image.new("RGB", (800, 600), (118, 118, 118)).save(blank)
            candidate = {
                "key": "fixture:blank",
                "source_type": "published_figure",
                "title": "blank fixture",
                "caption": "",
                "source_url": "fixture",
                "image_url": "fixture",
                "image_sha256": None,
                "source_verified": True,
                "path": blank,
            }
            row = screen.audit_candidate(candidate, {
                "fixture:blank": {
                    "cohort": "primary_full_plan",
                    "visual_review": "reviewed",
                }
            })
            self.assertIn("very_low_render_legibility", row["quality_flags"])
            self.assertEqual("exclude_from_style_training", row["disposition"])

    def test_changed_image_hash_requires_a_new_visual_review(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            image_path = Path(temp_dir) / "changed.png"
            Image.new("RGB", (800, 600), (140, 170, 110)).save(image_path)
            candidate = {
                "key": "fixture:changed",
                "source_type": "unlinked_review_image",
                "title": "changed fixture",
                "caption": "",
                "source_url": None,
                "image_url": None,
                "image_sha256": None,
                "source_verified": False,
                "path": image_path,
            }
            row = screen.audit_candidate(candidate, {
                "fixture:changed": {
                    "cohort": "primary_full_plan",
                    "visual_review": "reviewed",
                    "reviewed_image_sha256": "old-hash",
                }
            })
            self.assertIn("reviewed_label_image_hash_mismatch", row["quality_flags"])
            self.assertEqual("hold_for_manual_review", row["disposition"])

    def test_report_repeats_without_changing_decisions(self) -> None:
        first = screen.audit_training_set(PROJECT_ROOT, LABELS_PATH)
        second = screen.audit_training_set(PROJECT_ROOT, LABELS_PATH)
        fields = ("key", "image_sha256_actual", "disposition", "quality_flags", "features")
        first_rows = [{field: row[field] for field in fields} for row in first["items"]]
        second_rows = [{field: row[field] for field in fields} for row in second["items"]]
        self.assertEqual(first_rows, second_rows)


if __name__ == "__main__":
    unittest.main(verbosity=2)

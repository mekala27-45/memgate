import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate.tag_report import tag_report  # noqa: E402


def record(tags, value="secret"):
    return {"id": "x", "tags": tags, "value": value}


class TagReportTests(unittest.TestCase):
    def test_counts_untagged_and_singletons(self):
        report = tag_report([
            record(["work", "travel"]), record(["work"]), record([]),
            record(["typo-tag"]),
        ])
        self.assertEqual(report.tag_counts["work"], 2)
        self.assertEqual(report.untagged, 1)
        self.assertEqual(report.untagged_share, 0.25)
        self.assertIn("typo-tag", report.singleton_tags)

    def test_cooccurrence_pairs(self):
        report = tag_report([record(["a", "b", "c"]), record(["a", "b"])])
        self.assertEqual(report.cooccurrence["a + b"], 2)
        self.assertEqual(report.cooccurrence["a + c"], 1)

    def test_duplicate_tags_on_one_record_count_once(self):
        report = tag_report([record(["work", "work", " work "])])
        self.assertEqual(report.tag_counts, {"work": 1})

    def test_value_not_in_output(self):
        report = tag_report([record(["work"])])
        self.assertNotIn("secret", str(report.to_dict()))

    def test_empty_snapshot(self):
        report = tag_report([])
        self.assertEqual(report.total, 0)
        self.assertIsNone(report.untagged_share)

    def test_bad_tags_rejected(self):
        with self.assertRaises(ValueError):
            tag_report([{"tags": "work"}])


if __name__ == "__main__":
    unittest.main()

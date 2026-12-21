import unittest

from memgate.export_summary import export_summary

MANIFESTS = [
    {"scope": "profile", "records": 10, "exported_at": 1},
    {"scope": "notes", "records": 30, "exported_at": 2},
    {"scope": "profile", "records": 5},
]


class ExportSummaryTests(unittest.TestCase):
    def test_movement_counts(self):
        report = export_summary(MANIFESTS)
        self.assertEqual(report.exports, 3)
        self.assertEqual(report.records_exported, 45)
        self.assertEqual(report.by_scope, {"notes": 30, "profile": 15})
        self.assertEqual(report.largest_export, 30)
        self.assertEqual(report.undated, 1)

    def test_mean_size(self):
        self.assertAlmostEqual(export_summary(MANIFESTS).mean_export_size, 15.0)

    def test_no_exports(self):
        report = export_summary([])
        self.assertEqual(report.exports, 0)
        self.assertIsNone(report.mean_export_size)

    def test_bad_count_rejected(self):
        with self.assertRaises(ValueError):
            export_summary([{"records": -1}])

    def test_markdown_counts(self):
        self.assertIn("Records exported: 45", export_summary(MANIFESTS).to_markdown())


if __name__ == "__main__":
    unittest.main()

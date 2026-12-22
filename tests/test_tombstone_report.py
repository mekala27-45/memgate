import unittest

from memgate.tombstone_report import tombstone_report

NOW = 1_800_000_000.0
DAY = 86_400.0
RECORDS = [
    {"scope": "profile", "deleted_at": NOW - 10 * DAY},
    {"scope": "profile", "deleted_at": NOW - 300 * DAY},
    {"scope": "notes"},
]


class TombstoneReportTests(unittest.TestCase):
    def test_accumulation_shape(self):
        report = tombstone_report(RECORDS, now=NOW, window_days=180)
        self.assertEqual(report.tombstones, 3)
        self.assertEqual(report.undated, 1)
        self.assertEqual(report.by_scope, {"notes": 1, "profile": 2})
        self.assertEqual(report.past_window, 1)
        self.assertAlmostEqual(report.oldest_age_days, 300.0)

    def test_past_window_share(self):
        report = tombstone_report(RECORDS, now=NOW)
        self.assertAlmostEqual(report.past_window_share, 0.5)

    def test_no_tombstones(self):
        report = tombstone_report([], now=NOW)
        self.assertEqual(report.tombstones, 0)
        self.assertIsNone(report.past_window_share)

    def test_bad_window_rejected(self):
        with self.assertRaises(ValueError):
            tombstone_report([], now=NOW, window_days=0)

    def test_markdown_counts(self):
        self.assertIn("Tombstones: 3",
                      tombstone_report(RECORDS, now=NOW).to_markdown())


if __name__ == "__main__":
    unittest.main()

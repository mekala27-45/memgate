import unittest

from memgate.record_age import record_age_report

NOW = 1_800_000_000.0
DAY = 86_400.0
RECORDS = [
    {"scope": "profile", "created_at": NOW - 10 * DAY},
    {"scope": "profile", "created_at": NOW - 500 * DAY},
    {"scope": "notes", "created_at": NOW - 30 * DAY},
    {"scope": "notes"},
]


class RecordAgeTests(unittest.TestCase):
    def test_age_shape(self):
        report = record_age_report(RECORDS, now=NOW, window_days=365)
        self.assertEqual(report.records, 4)
        self.assertEqual(report.undated, 1)
        self.assertEqual(report.past_window, 1)
        self.assertAlmostEqual(report.median_age_days, 30.0)

    def test_by_scope(self):
        report = record_age_report(RECORDS, now=NOW)
        self.assertEqual(report.by_scope["profile"]["past_window"], 1)
        self.assertEqual(report.by_scope["notes"]["records"], 2)

    def test_past_window_share(self):
        report = record_age_report(RECORDS, now=NOW)
        self.assertAlmostEqual(report.past_window_share, 1 / 3)

    def test_empty_store(self):
        report = record_age_report([], now=NOW)
        self.assertEqual(report.records, 0)
        self.assertIsNone(report.past_window_share)

    def test_bad_window_rejected(self):
        with self.assertRaises(ValueError):
            record_age_report([], now=NOW, window_days=0)


if __name__ == "__main__":
    unittest.main()

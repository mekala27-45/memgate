import unittest

from memgate.scope_growth import scope_growth_report

NOW = 1_800_000_000.0
DAY = 86_400.0
RECORDS = (
    [{"scope": "notes", "created_at": NOW - DAY}] * 14
    + [{"scope": "notes", "created_at": NOW - 90 * DAY}] * 6
    + [{"scope": "profile", "created_at": NOW - DAY}] * 7
    + [{"scope": "profile"}]
)


class ScopeGrowthTests(unittest.TestCase):
    def test_growth_rates(self):
        report = scope_growth_report(RECORDS, now=NOW, window_days=7)
        self.assertEqual(report.records, 28)
        self.assertEqual(report.undated, 1)
        self.assertEqual(report.fastest_scope, "notes")
        notes = report.scopes[0]
        self.assertAlmostEqual(notes.daily_growth, 2.0)

    def test_days_to_quota(self):
        report = scope_growth_report(
            RECORDS, now=NOW, window_days=7, quotas={"notes": 40})
        notes = report.scopes[0]
        self.assertAlmostEqual(notes.days_to_quota, 10.0)

    def test_no_quota_no_projection(self):
        report = scope_growth_report(RECORDS, now=NOW)
        self.assertIsNone(report.scopes[0].days_to_quota)

    def test_empty_store(self):
        report = scope_growth_report([], now=NOW)
        self.assertEqual(report.records, 0)
        self.assertIsNone(report.fastest_scope)

    def test_bad_window_rejected(self):
        with self.assertRaises(ValueError):
            scope_growth_report([], now=NOW, window_days=0)


if __name__ == "__main__":
    unittest.main()

import unittest
from datetime import datetime

from memgate import MemoryStore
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

    def test_only_writes_in_the_closed_window_contribute_to_the_rate(self):
        now = datetime.fromisoformat("2026-12-22T12:00:00Z").timestamp()
        rows = [
            {"stored_at": "2026-12-15T07:00:00-05:00"},  # exactly at the cutoff
            {"created_at": now},
            {"created_at": "2026-12-15T11:59:59.999999Z"},
            {"created_at": "2026-12-22T12:00:00.000001Z"},
            {"created_at": "2026-02-29"},
        ]
        report = scope_growth_report(iter(rows), now=now, window_days=7, quotas={None: 9})
        scope, = report.scopes
        self.assertEqual((scope.records, report.undated), (5, 1))
        self.assertEqual(scope.recent_writes, 2)
        self.assertAlmostEqual(scope.daily_growth, 2 / 7)
        self.assertAlmostEqual(scope.days_to_quota, 14.0)

    def test_native_snapshot_can_be_full_without_a_write_rate(self):
        store = MemoryStore(clock=lambda: NOW)
        store.remember("user", "note", "one", scope="notes")
        rows = store.export()["facts"]
        for limit, days in ((0, 0.0), (1, 0.0), (2, None)):
            with self.subTest(limit=limit):
                report = scope_growth_report(rows, now=NOW, quotas={"notes": limit})
                self.assertEqual(report.undated, 1)
                self.assertIsNone(report.fastest_scope)
                self.assertEqual(report.scopes[0].recent_writes, 0)
                self.assertEqual(report.scopes[0].days_to_quota, days)

    def test_future_only_scope_does_not_outrank_observed_writes(self):
        rows = [{"scope": "future", "created_at": NOW + DAY}] * 2
        rows.append({"scope": "observed", "created_at": NOW})
        report = scope_growth_report(rows, now=NOW, quotas={"future": 3})
        self.assertEqual(report.fastest_scope, "observed")
        self.assertIsNone(report.scopes[1].days_to_quota)

    def test_nonfinite_bounds_are_rejected(self):
        for field in ("now", "window_days"):
            for value in (float("nan"), float("inf"), -float("inf")):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    scope_growth_report([], **{field: value})

    def test_empty_store(self):
        report = scope_growth_report([], now=NOW)
        self.assertEqual(report.records, 0)
        self.assertIsNone(report.fastest_scope)

    def test_bad_window_rejected(self):
        with self.assertRaises(ValueError):
            scope_growth_report([], now=NOW, window_days=0)


if __name__ == "__main__":
    unittest.main()

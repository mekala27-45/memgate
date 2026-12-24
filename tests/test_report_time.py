"""The same timestamps should produce the same counts across reports."""

import json
import math
import sys
import unittest

from memgate.record_age import record_age_report
from memgate.scope_growth import scope_growth_report
from memgate.tombstone_report import tombstone_report

DAY = 86_400
REPORTS = (record_age_report, scope_growth_report, tombstone_report)


class ReportTimeTests(unittest.TestCase):
    def test_fractional_window_distinguishes_neighboring_unix_timestamps(self):
        now = 1_800_000_000.0
        days = 1.000001
        start = now - days * DAY
        for stamp, past in (
            (math.nextafter(start, -math.inf), 1),
            (start, 0),
            (math.nextafter(start, math.inf), 0),
        ):
            with self.subTest(stamp=stamp):
                rows = [{"created_at": stamp}]
                age = record_age_report(rows, now=now, window_days=days)
                deleted = tombstone_report(rows, now=now, window_days=days)
                growth = scope_growth_report(rows, now=now, window_days=days)
                self.assertEqual(age.past_window, past)
                self.assertEqual(age.by_scope["default"]["past_window"], past)
                self.assertEqual(deleted.past_window, past)
                self.assertEqual(growth.scopes[0].recent_writes, 1 - past)

    def test_equivalent_timestamps_at_inclusive_cutoff(self):
        stamps = [
            0, 0.0, "1970-01-01", "19700101T000000", "1970-01-01T00:00:00Z",
            "1970-01-01T01:00:00+01", "1970-01-01T05:30:00+0530",
            "1969-12-31 20:00:00-04:00", "1970-01-01T05:30:59.123456+05:30:59.123456",
        ]
        rows = [{"created_at": stamp} for stamp in stamps]
        for report in REPORTS:
            with self.subTest(report=report.__name__):
                result = report(rows, now=DAY, window_days=1)
                self.assertEqual(result.undated, 0)
                if report is scope_growth_report:
                    self.assertEqual(result.scopes[0].recent_writes, len(stamps))
                else:
                    self.assertEqual(result.past_window, 0)
        self.assertEqual(record_age_report(rows, now=DAY).median_age_days, 1.0)
        self.assertEqual(tombstone_report(rows, now=DAY).oldest_age_days, 1.0)

    def test_bad_offsets_and_out_of_range_seconds_are_undated(self):
        stamps = [
            "1970-01-01T01:00:00+00:60", "19700101T010000+0060",
            "1970-01-01T00:00:00-00:99", "1970-01-01T00:01:00+00:00:60",
            "19700101T000100+000060", "1970-01-01T00:00:00+00:60:00.500",
            True, float("inf"), float("nan"), 10**400, -(10**400),
        ]
        rows = [{"scope": "notes", "created_at": stamp} for stamp in stamps]
        age = record_age_report(rows, now=DAY, window_days=1)
        growth = scope_growth_report(rows, now=DAY, window_days=1, quotas={"notes": len(rows)})
        deleted = tombstone_report(rows, now=DAY, window_days=1)
        for result in (age, growth, deleted):
            self.assertEqual(result.undated, len(rows))
            json.dumps(result.to_dict(), allow_nan=False)
        self.assertEqual(growth.scopes[0].records, len(rows))
        self.assertEqual(growth.scopes[0].days_to_quota, 0.0)
        self.assertEqual(growth.scopes[0].recent_writes, 0)
        self.assertIsNone(growth.fastest_scope)
        self.assertIsNone(age.median_age_days)
        self.assertIsNone(deleted.oldest_age_days)
        self.assertIsNone(age.past_window_share)
        self.assertIsNone(deleted.past_window_share)

    def test_fallback_fields_are_only_used_when_primary_is_absent(self):
        rows = [{"stored_at": 0}, {"created_at": 10**400, "stored_at": 0}]
        self.assertEqual(record_age_report(rows, now=DAY).undated, 1)
        self.assertEqual(scope_growth_report(rows, now=DAY).undated, 1)
        tombstones = [{"created_at": 0}, {"deleted_at": 10**400, "created_at": 0}]
        self.assertEqual(tombstone_report(tombstones, now=DAY).undated, 1)

    def test_invalid_report_options_fail_before_reading_rows(self):
        for report in REPORTS:
            for field in ("now", "window_days"):
                for value in (math.inf, -math.inf, math.nan, True, False, 10**400):
                    with self.subTest(report=report.__name__, field=field, value=value):
                        rows = iter([{"created_at": 0}])
                        with self.assertRaisesRegex(ValueError, field):
                            report(rows, **{field: value})
                        self.assertEqual(next(rows), {"created_at": 0})

    def test_finite_opposite_extremes_give_a_finite_age(self):
        limit = sys.float_info.max
        rows = [{"created_at": -limit}]
        for report in (record_age_report, tombstone_report):
            result = report(rows, now=limit, window_days=3e303)
            self.assertEqual(result.past_window, 1)
            json.dumps(result.to_dict(), allow_nan=False)
        growth = scope_growth_report(rows, now=limit, window_days=3e303)
        self.assertEqual(growth.scopes[0].recent_writes, 0)

    def test_unrepresentable_growth_and_projections_fail_explicitly(self):
        rows = [{"created_at": 0}]
        with self.assertRaisesRegex(ValueError, "growth rate"):
            scope_growth_report(rows, now=0, window_days=1e-309)
        for days, quota in [(1e308, 5), (1, 10**400)]:
            with self.subTest(days=days), self.assertRaisesRegex(ValueError, "days to quota"):
                scope_growth_report(rows, now=0, window_days=days, quotas={None: quota})

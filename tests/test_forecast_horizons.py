import json
import math
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate.expiry_forecast import forecast_expiry  # noqa: E402
from memgate.forecast_cli import render_forecast  # noqa: E402

DAY = 86_400


class ForecastHorizonTests(unittest.TestCase):
    def test_fractional_cutoff_at_unix_time_includes_deadline_and_dependents(self):
        now = 1_800_000_000.0
        days = 1.000001
        end = now + days * DAY
        rows = [
            {"expires_at": math.nextafter(end, -math.inf)},
            {"id": "source", "expires_at": end},
            {"derived_from": ["source"]},
            {"expires_at": math.nextafter(end, math.inf)},
        ]
        report = forecast_expiry(rows, now=now, horizons_days=[1, days, 2])
        self.assertEqual(report.within_horizon, {1: 0, days: 3, 2: 4})

    def test_fractional_horizons_keep_distinct_counts_in_every_format(self):
        rows = [{"expires_at": DAY}, {"expires_at": DAY + 0.05}]
        report = forecast_expiry(rows, now=0, horizons_days=[1.000001, 1, 1])
        self.assertEqual(report.to_dict()["within_horizon"], {"1.0": 1, "1.000001": 2})
        counts = json.loads(render_forecast(report, as_json=True))["within_days"]
        self.assertEqual(counts, {"1": 1, "1.000001": 2})
        text = render_forecast(report, as_json=False)
        self.assertIn("Within 1 day: 1", text)
        self.assertIn("Within 1.000001 days: 2", text)
        self.assertIn("within 1 day: 1", report.to_markdown())
        self.assertIn("within 1.000001 days: 2", report.to_markdown())

    def test_counts_only_includes_inherited_deadlines_without_building_details(self):
        rows = [
            {"derived_from": ["root"]},
            {"derived_from": ["root"], "expires_at": "invalid"},
            {"id": "root", "expires_at": DAY},
            {"expires_at": DAY * 8},
            {"expires_at": 0},
            {},
        ]
        with patch("memgate.expiry_forecast.ExpiringRecord", side_effect=AssertionError):
            report = forecast_expiry(iter(rows), now=0, soonest_limit=0)
        self.assertEqual(report.soonest, ())
        self.assertEqual(report.within_horizon, {1: 2, 7: 2, 30: 3})
        self.assertEqual((report.expired, report.malformed, report.no_expiry), (1, 1, 1))
        self.assertEqual(report.by_scope["unattributed"]["upcoming"], 3)

    def test_ties_use_input_order_even_when_derived_rows_are_visited_last(self):
        rows = [
            {"scope": "first", "derived_from": ["source"]},
            {"id": "record-0", "scope": "second", "expires_at": DAY},
            {"id": "source", "expires_at": DAY},
            {"id": "bad", "derived_from": ["source"], "expires_at": False},
        ]
        report = forecast_expiry(rows, now=0, horizons_days=[], soonest_limit=1)
        self.assertEqual(report.within_horizon, {})
        self.assertEqual([(e.record_id, e.scope) for e in report.soonest], [("record-0", "first")])

    def test_many_windows_and_limits_match_a_direct_count_and_stable_sort(self):
        rows = [
            {"id": str(i % 11), "expires_at": (i * 37 % 103 - 2) * DAY, "scope": str(i)}
            for i in range(300)
        ]
        upcoming = [row for row in rows if row["expires_at"] > 0]
        upcoming.sort(key=lambda row: (row["expires_at"], row["id"]))
        windows = range(90, 0, -1)
        expected = {d: sum(row["expires_at"] <= d * DAY for row in upcoming) for d in windows}
        for limit in (0, 1, 9, len(rows)):
            report = forecast_expiry(rows, now=0, horizons_days=windows, soonest_limit=limit)
            self.assertEqual(report.within_horizon, expected)
            self.assertEqual(
                [e.scope for e in report.soonest],
                [row["scope"] for row in upcoming[:limit]],
            )

    def test_extreme_finite_timestamps_still_have_a_finite_distance_in_days(self):
        report = forecast_expiry(
            [{"expires_at": 1.7e308}], now=-1.7e308, horizons_days=[3e303, 4e303]
        )
        self.assertEqual(report.within_horizon, {3e303: 0, 4e303: 1})
        self.assertTrue(math.isfinite(report.soonest[0].days_remaining))
        json.dumps(report.to_dict(), allow_nan=False)

    def test_invalid_limits_fail_before_consuming_input(self):
        def records():
            self.fail("read records before checking the limit")
            yield {}

        for limit in (-1, 0.5, True):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                forecast_expiry(records(), now=0, soonest_limit=limit)

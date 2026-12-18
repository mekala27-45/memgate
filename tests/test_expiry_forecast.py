import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate.expiry_forecast import forecast_expiry  # noqa: E402

NOW = 1_000_000.0
DAY = 86_400.0


def record(record_id, expires_at=None, scope=None, value="secret value"):
    return {
        "id": record_id, "subject": "user", "predicate": "prefers",
        "value": value, "tags": [], "derived_from": [],
        "expires_at": expires_at, "scope": scope,
    }


class ExpiryForecastTests(unittest.TestCase):
    def test_buckets_expired_upcoming_and_no_expiry(self):
        report = forecast_expiry([
            record("old", NOW - DAY),
            record("soon", NOW + 0.5 * DAY),
            record("later", NOW + 20 * DAY),
            record("forever"),
        ], now=NOW)
        self.assertEqual(report.total, 4)
        self.assertEqual(report.expired, 1)
        self.assertEqual(report.no_expiry, 1)
        self.assertEqual(report.within_horizon[1.0], 1)
        self.assertEqual(report.within_horizon[7.0], 1)
        self.assertEqual(report.within_horizon[30.0], 2)

    def test_soonest_sorted_and_value_free(self):
        report = forecast_expiry([
            record("b", NOW + 5 * DAY, scope="work"),
            record("a", NOW + 1 * DAY, scope="home"),
        ], now=NOW)
        self.assertEqual([e.record_id for e in report.soonest], ["a", "b"])
        self.assertNotIn("secret value", str(report.to_dict()))
        self.assertNotIn("secret value", report.to_markdown())

    def test_by_scope_counts(self):
        report = forecast_expiry([
            record("a", NOW - DAY, scope="work"),
            record("b", None, scope="work"),
            record("c", NOW + DAY),
        ], now=NOW)
        self.assertEqual(report.by_scope["work"]["expired"], 1)
        self.assertEqual(report.by_scope["work"]["no_expiry"], 1)
        self.assertEqual(report.by_scope["unattributed"]["upcoming"], 1)

    def test_malformed_expiry_counted_apart(self):
        report = forecast_expiry([
            record("a", "tomorrow"), record("b", True), record("c", float("inf")),
        ], now=NOW)
        self.assertEqual(report.malformed, 3)
        self.assertEqual(report.expired, 0)

    def test_custom_horizons_sorted_and_deduped(self):
        report = forecast_expiry([record("a", NOW + 3 * DAY)], now=NOW,
                                 horizons_days=[7, 1, 7])
        self.assertEqual(report.horizons_days, (1.0, 7.0))
        self.assertEqual(report.within_horizon[7.0], 1)

    def test_invalid_horizon_and_now_rejected(self):
        with self.assertRaises(ValueError):
            forecast_expiry([], now=NOW, horizons_days=[0])
        with self.assertRaises(ValueError):
            forecast_expiry([], now=float("nan"))

    def test_empty_snapshot(self):
        report = forecast_expiry([], now=NOW)
        self.assertEqual(report.total, 0)
        self.assertEqual(report.soonest, ())

    def test_soonest_limit(self):
        records = [record(str(i), NOW + (i + 1) * DAY) for i in range(5)]
        report = forecast_expiry(records, now=NOW, soonest_limit=2)
        self.assertEqual(len(report.soonest), 2)

    def test_missing_id_gets_positional_label(self):
        row = record("x", NOW + DAY)
        del row["id"]
        report = forecast_expiry([row], now=NOW)
        self.assertEqual(report.soonest[0].record_id, "record-0")

    def test_non_mapping_rejected(self):
        with self.assertRaises(ValueError):
            forecast_expiry(["nope"], now=NOW)


if __name__ == "__main__":
    unittest.main()

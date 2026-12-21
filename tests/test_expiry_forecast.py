import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate.expiry_forecast import forecast_expiry  # noqa: E402
from memgate.store import MemoryStore  # noqa: E402

NOW = 1_000_000.0
DAY = 86_400.0


def record(record_id, expires_at=None, scope=None, value="secret value"):
    return {
        "id": record_id, "subject": "user", "predicate": "prefers",
        "value": value, "tags": [], "derived_from": [],
        "expires_at": expires_at, "scope": scope,
    }


class ExpiryForecastTests(unittest.TestCase):
    def test_export_forecast_matches_cascading_sweep_and_receipt(self):
        now = NOW
        store = MemoryStore(clock=lambda: now)
        root = store.remember("trip", "city", "private-city", scope="home", expires_at=NOW + DAY)
        child = store.remember(
            "trip", "plan", "private-plan", scope="work", derived_from=(root.fact_id,)
        )
        store.remember(
            "trip", "draft", "private-draft", scope="work",
            derived_from=(child.fact_id,), expires_at=NOW + 10 * DAY,
        )
        store.remember("other", "city", "private-other", scope="home")
        snapshot = store.export()["facts"]
        report = forecast_expiry(reversed(snapshot), now=now)
        self.assertEqual(report.within_horizon, {1.0: 3, 7.0: 3, 30.0: 3})
        self.assertEqual(report.no_expiry, 1)
        self.assertEqual(report.by_scope["work"]["upcoming"], 2)
        self.assertEqual([item.expires_at for item in report.soonest], [NOW + DAY] * 3)
        self.assertNotIn("private-", str(report.to_dict()) + report.to_markdown())
        self.assertIsNone(snapshot[1]["expires_at"])
        self.assertEqual(snapshot[2]["expires_at"], NOW + 10 * DAY)

        now += DAY
        self.assertEqual(store.expire_due(), report.within_horizon[1.0])
        self.assertEqual(store.consent_receipts()[-1]["count"], 3)
        self.assertEqual(forecast_expiry(snapshot, now=now).expired, 3)

    def test_earliest_bound_wins_once_over_multiple_paths(self):
        rows = [
            {**record("leaf"), "derived_from": ["left", "right"]},
            {**record("left", NOW + DAY), "derived_from": ["root"]},
            {**record("right"), "derived_from": ["root", "missing"]},
            record("root", NOW + 5 * DAY),
        ]
        report = forecast_expiry(rows, now=NOW)
        self.assertEqual(report.within_horizon, {1.0: 2, 7.0: 4, 30.0: 4})
        self.assertEqual([e.record_id for e in report.soonest], ["leaf", "left", "right", "root"])

    def test_cycles_terminate_and_missing_parents_cannot_supply_a_bound(self):
        rows = [
            {**record("a"), "derived_from": ["b"]},
            {**record("b", NOW), "derived_from": ["a"]},
            {**record("c"), "derived_from": ["missing"]},
            {**record("d", "tomorrow"), "derived_from": ["a"]},
        ]
        report = forecast_expiry(rows, now=NOW)
        self.assertEqual((report.expired, report.no_expiry, report.malformed), (2, 1, 1))

    def test_ambiguous_parent_or_malformed_links_are_rejected(self):
        for rows in [
            [record("a"), record("a", NOW), {**record("b"), "derived_from": ["a"]}],
            [{**record("b"), "derived_from": "a"}],
            [{**record("b"), "derived_from": [None]}],
        ]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                forecast_expiry(rows, now=NOW)

    def test_long_chain_uses_an_iterative_walk(self):
        rows = [record("0", NOW + DAY)]
        rows.extend({**record(str(i)), "derived_from": [str(i - 1)]} for i in range(1, 1500))
        report = forecast_expiry(rows, now=NOW, soonest_limit=1)
        self.assertEqual(report.within_horizon[1.0], len(rows))
        self.assertEqual(len(report.soonest), 1)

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

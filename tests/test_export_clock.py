"""Boundary behavior when a deadline arrives during a read or export."""

import unittest
from unittest.mock import Mock

from memgate import MemoryStore, forecast_expiry


class ExportClockTests(unittest.TestCase):
    def setUp(self):
        self.clock = Mock(return_value=90)
        self.store = MemoryStore(clock=self.clock)

    def cross_deadline(self, start=100):
        # The operation starts just before the deadline and the next tick hits it.
        def tick():
            self.clock.side_effect = None
            self.clock.return_value = start + 1
            return start

        self.clock.side_effect = tick

    def test_hold_ending_at_retention_never_reveals_a_fact_or_its_child(self):
        parent = self.store.remember("trip", "time", "noon", expires_at=101)
        child = self.store.remember("trip", "arrival", "lunch", derived_from=(parent.fact_id,))
        self.store.withhold(parent.fact_id, scope="work", until=101)
        # At 100 both facts are hidden. At 101 both have expired.
        for read, args, expected in (
            (self.store.get, (parent.fact_id,), None),
            (self.store.get, (child.fact_id,), None),
            (self.store.search, ("trip",), []),
            (self.store.list_facts, (), []),
            (self.store.count, (), 0),
        ):
            with self.subTest(read=read.__name__, args=args):
                self.cross_deadline()
                self.assertEqual(read(*args, scope="work"), expected)
        self.assertEqual(self.store.expire_due(), 2)

    def test_expiry_receipt_does_not_release_an_unrelated_hold_mid_read(self):
        self.store.remember("trip", "time", "noon", expires_at=100)
        city = self.store.remember("trip", "city", "Lisbon")
        self.store.withhold(city.fact_id, until=101)
        self.cross_deadline()
        self.assertEqual(self.store.list_facts(), [])
        self.assertEqual([fact["id"] for fact in self.store.list_facts()], [city.fact_id])

    def test_forecast_uses_the_same_instant_as_the_exported_facts(self):
        parent = self.store.remember("trip", "time", "noon", expires_at=101)
        self.store.remember("trip", "arrival", "lunch", derived_from=(parent.fact_id,))
        self.cross_deadline()
        document = self.store.export()
        manifest = document["manifest"]
        forecast = forecast_expiry(document["facts"], now=manifest["generated_at"])
        self.assertEqual(forecast.expired, 0)
        self.assertEqual(forecast.within_horizon[1], 2)
        self.assertEqual(manifest["generated_at"], 100)
        self.assertEqual(manifest["counts"]["visible"], 2)

        after = self.store.export()
        self.assertEqual(after["facts"], [])
        self.assertEqual(after["manifest"]["generated_at"], 101)
        self.assertEqual(after["manifest"]["counts"]["expired_total"], 2)

    def test_manifest_and_facts_agree_on_a_timed_hold(self):
        parent = self.store.remember("trip", "time", "noon")
        self.store.remember("trip", "arrival", "lunch", derived_from=(parent.fact_id,))
        self.store.withhold(parent.fact_id, scope="work", until=101)
        self.cross_deadline()
        document = self.store.export(scope="work")
        self.assertEqual(document["facts"], [])
        counts = document["manifest"]["counts"]
        self.assertEqual(counts["withheld_direct"], 1)
        self.assertEqual(counts["withheld_derived"], 1)
        self.assertEqual(document["manifest"]["hold_scopes"][0]["next_expiry"], 101)
        self.assertEqual(len(self.store.export(scope="work")["facts"]), 2)

    def test_manifest_only_uses_one_cutoff_even_when_purge_writes_a_receipt(self):
        self.store.remember("trip", "time", "noon", expires_at=100)
        self.store.remember("trip", "city", "home", expires_at=3701)
        self.cross_deadline()
        manifest = self.store.export_manifest()
        self.assertEqual(manifest["generated_at"], 100)
        self.assertEqual(manifest["counts"]["expired_total"], 1)
        self.assertEqual(manifest["expiry_buckets"]["visible"]["within_1d"], 1)
        after = self.store.export_manifest()
        self.assertEqual(after["expiry_buckets"]["visible"]["within_1h"], 1)

"""Quota usage and its timestamp describe the same stored facts."""

import unittest
from itertools import count
from unittest.mock import Mock

from memgate import MemoryStore, QuotaExceeded


class QuotaSnapshotTests(unittest.TestCase):
    def test_clock_crosses_parent_deadline_between_reports(self):
        clock = Mock(return_value=90)
        store = MemoryStore(clock=clock)
        parent = store.remember("s", "p", "root", scope="one", expires_at=100)
        store.remember("s", "p", "child", scope="two", derived_from=[parent.fact_id])
        store.set_scope_quota("two", max_facts=1)
        store.remember("s", "p", "independent", expires_at=101)

        # The expiry audit and receipt may read the clock while reporting.
        clock.side_effect = count(99)
        before = store.quota_report()
        at = store.quota_report()
        self.assertEqual((before["generated_at"], before["totals"]["facts"]), (99, 3))
        self.assertEqual((at["generated_at"], at["totals"]["facts"]), (100, 1))
        self.assertEqual([row["scope"] for row in at["scopes"]], [None, "two"])
        self.assertEqual(at["scopes"][1]["facts_remaining"], 1)
        self.assertEqual(store.quota_report()["totals"]["facts"], 0)

    def test_withheld_bytes_and_empty_scopes_are_preserved(self):
        store = MemoryStore()
        held = store.remember("s", "p", "café", tags=["東"])
        store.withhold(held.fact_id)
        store.remember("s", "p", "value", scope="default")
        store.set_scope_quota("empty", max_bytes=20)
        store.set_scope_quota("blocked", max_facts=0)
        with self.assertRaises(QuotaExceeded):
            store.remember("s", "p", "denied", scope="blocked")
        store.clear_scope_quota("blocked")
        report = store.quota_report()
        self.assertEqual(
            [(r["scope"], r["facts"], r["bytes"], r["blocked_total"]) for r in report["scopes"]],
            [(None, 1, 10, 0), ("blocked", 0, 0, 1), ("default", 1, 7, 0), ("empty", 0, 0, 0)],
        )
        self.assertEqual(report["totals"], {"facts": 2, "bytes": 17, "scopes": 4, "blocked_total": 1})
        self.assertNotIn("café", str(report))

    def test_fact_visits_do_not_multiply_by_number_of_scopes(self):
        class CountVisits(dict):
            visits = 0

            def values(self):
                for fact in super().values():
                    self.visits += 1
                    yield fact

        store = MemoryStore()
        for i in range(200):
            store.remember("s", "p", str(i), scope=str(i))
        store._facts = CountVisits(store._facts)
        report = store.quota_report()
        self.assertEqual(report["totals"]["facts"], 200)
        self.assertEqual(report["totals"]["scopes"], 200)
        # One pass checks expiry, another totals the live facts.
        self.assertLessEqual(store._facts.visits, 2 * len(store._facts))

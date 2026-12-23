import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate import MemoryStore, scope_balance_report  # noqa: E402


def record(scope, value="fact"):
    return {"id": "x", "scope": scope, "value": value, "subject": "user"}


class ScopeBalanceTests(unittest.TestCase):
    def test_counts_shares_and_bytes(self):
        report = scope_balance_report([record("work"), record("work"), record("home")])
        self.assertEqual(report.total_facts, 3)
        work = report.scopes[0]
        self.assertEqual(work.scope, "work")
        self.assertAlmostEqual(work.share, 2 / 3)
        self.assertGreater(work.record_bytes, work.value_bytes)

    def test_quota_headroom_and_near_ceiling(self):
        report = scope_balance_report(
            [record("work")] * 9, quotas={"work": {"max_facts": 10}})
        self.assertEqual(report.scopes[0].fact_headroom, 1)
        self.assertEqual(report.near_ceiling, ("work",))

    def test_over_quota_reported_not_clamped(self):
        report = scope_balance_report(
            [record("work")] * 3, quotas={"work": {"max_facts": 2}})
        self.assertTrue(report.scopes[0].over_quota)
        self.assertEqual(report.scopes[0].fact_headroom, -1)

    def test_unattributed_scope(self):
        report = scope_balance_report([record(None)])
        self.assertEqual(report.scopes[0].scope, "unattributed")

    def test_value_text_not_in_output(self):
        report = scope_balance_report([record("work", value="secret fact")])
        self.assertNotIn("secret fact", str(report.to_dict()))

    def test_native_export_uses_store_bytes_for_limits(self):
        store = MemoryStore(clock=lambda: 1)
        store.remember("user", "note", "café", tags=("x",), scope="work")
        records = store.export()["facts"]
        cases = ((14, 0, True), (20, 6, False), (13, -1, True), (0, -14, True))
        for limit, remaining, near in cases:
            with self.subTest(limit=limit):
                store.set_scope_quota("work", max_bytes=limit)
                usage = store.quota_report()["scopes"][0]
                report = scope_balance_report(records, quotas={"work": {"max_bytes": limit}})
                row = report.scopes[0]
                self.assertEqual(row.byte_headroom, remaining)
                self.assertEqual(row.over_quota, usage["over_quota"])
                self.assertEqual("work" in report.near_ceiling, near)
                self.assertEqual(row.quota_bytes, usage["bytes"])
                self.assertEqual(row.to_dict()["quota_bytes"], 14)
                self.assertEqual(row.value_bytes, 5)
                self.assertGreater(row.record_bytes, row.quota_bytes)
                self.assertNotIn("café", str(report.to_dict()) + report.to_markdown())

    def test_scope_totals_exclude_ids_and_lineage(self):
        store = MemoryStore(clock=lambda: 1)
        parent = store.remember("a", "b", "c", tags=("x", "日"))
        store.remember("d", "e", "f", derived_from=(parent.fact_id,), expires_at=400)
        records = store.export()["facts"]
        report = scope_balance_report(iter(records), quotas={None: {"max_bytes": 10}})
        row = report.scopes[0]
        self.assertEqual(row.quota_bytes, 10)
        self.assertEqual(row.quota_bytes, store.quota_report()["scopes"][0]["bytes"])
        self.assertEqual(row.byte_headroom, 0)
        self.assertFalse(row.over_quota)

    def test_partial_rows_use_serialized_size_for_the_whole_scope(self):
        full = {"scope": "work", "subject": "a", "predicate": "b", "value": "c", "tags": []}
        rows = [full, record("work"), dict(full, scope="home")]
        report = scope_balance_report(rows, quotas={"work": {"max_bytes": 200}})
        reversed_report = scope_balance_report(reversed(rows), quotas={"work": {"max_bytes": 200}})
        self.assertEqual(report, reversed_report)
        work, home = report.scopes
        self.assertIsNone(work.quota_bytes)
        self.assertEqual(work.byte_headroom, 200 - work.record_bytes)
        self.assertEqual(home.quota_bytes, 3)

    def test_empty_snapshot(self):
        report = scope_balance_report([])
        self.assertEqual(report.total_facts, 0)
        self.assertEqual(report.scopes, ())


if __name__ == "__main__":
    unittest.main()

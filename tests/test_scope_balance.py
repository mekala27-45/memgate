import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate.scope_balance import scope_balance_report  # noqa: E402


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

    def test_empty_snapshot(self):
        report = scope_balance_report([])
        self.assertEqual(report.total_facts, 0)
        self.assertEqual(report.scopes, ())


if __name__ == "__main__":
    unittest.main()

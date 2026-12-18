import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate import MemoryStore, audit_records, audit_store  # noqa: E402


def record(record_id, subject="user", predicate="prefers", value="morning flights",
           **extra):
    base = {
        "id": record_id,
        "subject": subject,
        "predicate": predicate,
        "value": value,
        "tags": [],
        "derived_from": [],
        "expires_at": None,
        "scope": None,
    }
    base.update(extra)
    return base


class RecallAuditRecordTests(unittest.TestCase):
    def test_clean_snapshot_scores_full_marks(self):
        report = audit_records([record("f1"), record("f2", value="window seat")], now=100.0)
        self.assertTrue(report.ok)
        self.assertEqual(report.score, 100)
        self.assertEqual(report.grade, "clean")
        self.assertEqual(report.findings, [])
        self.assertEqual(report.records_checked, 2)

    def test_expired_record_still_recallable_is_high(self):
        report = audit_records(
            [record("f1", expires_at=50.0), record("f2", value="window seat")],
            now=100.0,
        )
        self.assertFalse(report.ok)
        self.assertEqual(report.counts_by_severity()["high"], 1)
        finding = report.findings[0]
        self.assertEqual(finding.code, "expired_recallable")
        self.assertEqual(finding.record_ids, ("f1",))
        self.assertEqual(report.score, 80)

    def test_future_expiry_is_not_a_finding(self):
        report = audit_records([record("f1", expires_at=500.0)], now=100.0)
        self.assertEqual(report.findings, [])

    def test_withheld_value_in_record_is_critical_and_value_free(self):
        report = audit_records(
            [record("f1", predicate="salary band", value="Band Seven!")],
            now=100.0,
            withheld_values=["band seven"],
        )
        self.assertEqual(report.grade, "fail")
        finding = report.findings[0]
        self.assertEqual(finding.code, "withheld_value_recallable")
        self.assertEqual(finding.severity, "critical")
        self.assertNotIn("band seven", str(report.to_dict()).lower())
        self.assertIsNotNone(finding.value_fingerprint)

    def test_forgotten_value_leaks_through_surfaces(self):
        report = audit_records(
            [record("f1")],
            now=100.0,
            forgotten_values=["Northwind Traders"],
            surfaces={
                "search": [record("f9", value="northwind traders badge")],
                "export": {"facts": [], "manifest": {"note": "clean"}},
            },
        )
        leaks = [item for item in report.findings if item.code == "forgotten_value_leak"]
        self.assertEqual(len(leaks), 1)
        self.assertEqual(leaks[0].surface, "search")
        self.assertEqual(report.surfaces_checked, ("export", "search"))

    def test_duplicate_normalized_fact_is_medium(self):
        report = audit_records(
            [record("f1", value="Cafe Northwind."),
             record("f2", value="cafe  northwind")],
            now=100.0,
        )
        codes = [item.code for item in report.findings]
        self.assertEqual(codes, ["duplicate_fact"])
        self.assertEqual(report.findings[0].record_ids, ("f1", "f2"))
        self.assertEqual(report.score, 92)

    def test_same_value_under_different_contexts_is_low(self):
        report = audit_records(
            [record("f1", value="band seven"),
             record("f2", subject="team", predicate="budget", value="Band Seven")],
            now=100.0,
        )
        codes = [item.code for item in report.findings]
        self.assertEqual(codes, ["duplicate_value"])
        self.assertEqual(report.findings[0].severity, "low")
        self.assertTrue(report.ok)

    def test_missing_provenance_fields_are_named(self):
        broken = record("f1")
        del broken["derived_from"]
        broken["subject"] = "  "
        report = audit_records([broken], now=100.0)
        finding = report.findings[0]
        self.assertEqual(finding.code, "missing_provenance")
        self.assertIn("derived_from", finding.message)
        self.assertIn("subject", finding.message)

    def test_dangling_lineage_only_when_checked(self):
        records = [record("f2", derived_from=["f1"])]
        self.assertEqual(audit_records(records, now=100.0).findings, [])
        report = audit_records(records, now=100.0, check_lineage=True)
        self.assertEqual(report.findings[0].code, "dangling_lineage")

    def test_findings_sort_by_severity_then_code(self):
        report = audit_records(
            [record("f1", value="band seven", expires_at=10.0),
             record("f2", subject="team", predicate="budget", value="band seven")],
            now=100.0,
            withheld_values=["band seven"],
        )
        severities = [item.severity for item in report.findings]
        self.assertEqual(severities, ["critical", "critical", "high", "low"])
        self.assertEqual(report.score, 0)


class RecallAuditStoreTests(unittest.TestCase):
    def test_store_audit_clean_when_controls_hold(self):
        store = MemoryStore(salt="t", clock=lambda: 100.0)
        store.remember("user", "prefers", "morning flights")
        pay = store.remember("user", "salary band", "band seven").fact_id
        store.withhold(pay, scope="work")
        job = store.remember("user", "employer", "Northwind Traders").fact_id
        store.forget(job)
        report = audit_store(
            store,
            scope="work",
            now=100.0,
            withheld_values=["band seven"],
            forgotten_values=["Northwind Traders"],
        )
        self.assertTrue(report.ok, report.to_dict())
        self.assertEqual(report.findings, [])
        self.assertEqual(report.surfaces_checked, ("export", "search"))

    def test_store_audit_flags_value_visible_in_wrong_scope(self):
        store = MemoryStore(salt="t", clock=lambda: 100.0)
        pay = store.remember("user", "salary band", "band seven").fact_id
        store.withhold(pay, scope="work")
        report = audit_store(
            store, scope="home", now=100.0, withheld_values=["band seven"]
        )
        codes = {item.code for item in report.findings}
        self.assertIn("withheld_value_recallable", codes)
        self.assertIn("withheld_value_leak", codes)
        self.assertEqual(report.grade, "fail")

    def test_store_audit_warns_before_retention_bound(self):
        store = MemoryStore(salt="t", clock=lambda: 100.0)
        store.remember("user", "session note", "gate code seven", expires_at=150.0)
        report = audit_store(store, now=200.0)
        self.assertEqual(report.findings[0].code, "expired_recallable")


if __name__ == "__main__":
    unittest.main()

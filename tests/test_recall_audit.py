import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_native_and_serialized_surfaces_agree_on_decoded_text(self):
        payload = {"facts": [{"value": "CAFÉ\tNord"}, {"tags": ["東京"]}]}
        report = audit_records(
            [], withheld_values=["cafe nord"], forgotten_values=["東京"],
            surfaces={"search": payload, "export": json.dumps(payload)},
        )
        self.assertEqual(len(report.findings), 4)
        for code in ("withheld_value_leak", "forgotten_value_leak"):
            hits = [f for f in report.findings if f.code == code]
            self.assertEqual([f.surface for f in hits], ["export", "search"])
            self.assertEqual(hits[0].value_fingerprint, hits[1].value_fingerprint)
        rendered = json.dumps(report.to_dict(), ensure_ascii=False).casefold()
        for text in ("café", "nord", "東京"):
            self.assertNotIn(text, rendered)

    def test_decode_once_and_keep_unrelated_fields_separate(self):
        report = audit_records(
            [], withheld_values=["u00e9", "東京", "river stone", "blue sky"],
            surfaces={
                "native": {"items": ["café", "river", "stone"]},
                "serialized": json.dumps({"name": "café", "blue": "sky"}),
                "literal": json.dumps(r"\u6771\u4eac"),
            },
        )
        self.assertEqual(report.findings, [])

    def test_export_bytes_and_bom_text_match_the_same_fields_and_duplicate_keys(self):
        document = r'{"city":"\u6771\u4eac","city":"other","caf\u00e9\tnord":1}'
        expected = audit_records(
            [], withheld_values=["cafe nord"], forgotten_values=["東京"],
            surfaces={"export": document},
        )
        self.assertEqual(expected.counts_by_severity()["critical"], 2)
        for payload in (
            document.encode(), bytearray(document, "utf-8"),
            "\ufeff" + document, document.encode("utf-8-sig"),
            bytearray(document, "utf-8-sig"),
        ):
            with self.subTest(kind=type(payload).__name__):
                actual = audit_records(
                    [], withheld_values=["cafe nord"], forgotten_values=["東京"],
                    surfaces={"export": payload},
                )
                self.assertEqual(actual.to_dict(), expected.to_dict())

    def test_byte_surfaces_preserve_field_boundaries_and_decode_only_once(self):
        report = audit_records(
            [], withheld_values=["river stone", "東京", "blue sky"],
            surfaces={
                "array": json.dumps(["river", "stone"]).encode(),
                "literal": json.dumps(r"\u6771\u4eac").encode("utf-8-sig"),
                "object": b'{"blue":"sky"}',
            },
        )
        self.assertEqual(report.findings, [])
        for payload in ("東京".encode(), '{"city":"東京"'.encode(), json.dumps("東京").encode()):
            with self.subTest(payload=payload):
                report = audit_records([], forgotten_values=["東京"], surfaces={"file": payload})
                self.assertEqual([f.code for f in report.findings], ["forgotten_value_leak"])
                self.assertNotIn("東京", str(report.to_dict()))

    def test_unreadable_exports_cannot_produce_clean_reports(self):
        for payload in (b"private\xff", bytearray(b'{"city":"\xe6\x9d')):
            with self.assertRaisesRegex(ValueError, "^audit surface must be valid UTF-8$"):
                audit_records([], forgotten_values=["東京"], surfaces={"file": payload})
        with patch("memgate.recall_audit.json.loads", side_effect=RecursionError):
            with self.assertRaisesRegex(ValueError, "^audit surface JSON is too deeply nested$"):
                audit_records([], forgotten_values=["東京"], surfaces={"file": json.dumps(["東京"])})

    def test_serialized_string_duplicate_keys_and_plain_text(self):
        report = audit_records(
            [], forgotten_values=["東京"],
            surfaces={
                "scalar": json.dumps("東京"),
                "duplicate": r'{"city":"\u6771\u4eac","city":"other"}',
                "key": json.dumps({"東京": 1}),
                "plain": '{"city": "東京"',
            },
        )
        self.assertEqual([f.surface for f in report.findings],
                         ["duplicate", "key", "plain", "scalar"])

    def test_recall_audit_matches_one_field_at_a_time(self):
        row = record("f1", subject="river", predicate="stone", tags=["blue", "sky"])
        self.assertEqual(audit_records(
            [row], withheld_values=["river stone", "blue sky"]
        ).findings, [])

    def test_deep_surfaces_and_repeated_references(self):
        value = {"note": "東京"}
        nested = [value, value]
        for _ in range(1500):
            nested = [nested]
        document = '{"k":' * 600 + json.dumps("東京") + '}' * 600
        report = audit_records(
            [], withheld_values=["東京"], surfaces={"native": nested, "export": document}
        )
        self.assertEqual([f.surface for f in report.findings], ["export", "native"])
        nested.append(nested)
        with self.assertRaisesRegex(ValueError, "circular"):
            audit_records([], withheld_values=["東京"], surfaces={"native": nested})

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

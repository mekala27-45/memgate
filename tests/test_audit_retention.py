"""Recall audits should describe the same expiry cascade as the store."""

import unittest
from unittest.mock import patch

from memgate import MemoryStore, audit_records, audit_store, forecast_expiry


def row(key, parents=(), deadline=None):
    return {"id": key, "subject": "s", "predicate": "p", "value": f"private {key}",
            "derived_from": parents, "expires_at": deadline}


def expired(report):
    return [f.record_ids[0] for f in report.findings if f.code == "expired_recallable"]


class AuditRetentionTests(unittest.TestCase):
    def test_live_audit_uses_store_clock_and_explicit_time_is_a_projection(self):
        now = [100]
        store = MemoryStore(clock=lambda: now[0])
        parent = store.remember("s", "p", "parent", expires_at=200).fact_id
        child = store.remember("s", "p", "child", derived_from=[parent]).fact_id
        leaf = store.remember("s", "p", "leaf", derived_from=[child], expires_at=300).fact_id
        with patch("memgate.recall_audit.time.time", return_value=1000):
            self.assertEqual(expired(audit_store(store)), [])
        self.assertEqual(expired(audit_store(store, now=199)), [])
        self.assertEqual(expired(audit_store(store, now=200)), [parent, child, leaf])
        self.assertEqual(store.count(), 3)
        now[0] = 200
        self.assertEqual(store.expire_due(), 3)

    def test_diamond_counts_each_expired_record_once_in_any_order(self):
        records = [row("leaf", ["a", "b"], 300), row("b", ["root"]),
                   row("a", ["root"], 200), row("root", deadline=100), row("other")]
        for rows in (records, records[::-1]):
            report = audit_records(iter(rows), now=100)
            self.assertEqual(expired(report), ["a", "b", "leaf", "root"])
            self.assertEqual(len(expired(report)), forecast_expiry(rows, now=100).expired)
            self.assertNotIn("private", str(report.to_dict()))

    def test_ambiguous_and_missing_ids_do_not_invent_expiry(self):
        rows = [row("x", deadline=1), row("x", deadline=3), row("a", ["x"]),
                row("b", ["absent"]), row("c", "x"), row("d", [None, "due"]),
                row("due", deadline=2)]
        report = audit_records(rows, now=2, check_lineage=True)
        self.assertEqual(expired(report), ["d", "due", "x"])
        findings = {(f.code, f.record_ids) for f in report.findings}
        self.assertIn(("ambiguous_lineage", ("a",)), findings)
        self.assertIn(("dangling_lineage", ("b",)), findings)
        self.assertIn(("missing_provenance", ("c",)), findings)
        self.assertIn(("missing_provenance", ("d",)), findings)
        with self.assertRaises(ValueError):
            forecast_expiry(rows, now=2)

    def test_deep_cycle_and_unconnected_cycle(self):
        rows = [row("0", ["1499"], 10)]
        rows.extend(row(str(i), [str(i-1)]) for i in range(1, 1500))
        rows.append(row("outside", ["outside"]))
        self.assertEqual(len(expired(audit_records(rows, now=10))), 1500)

    def test_list_only_leak_remains_visible_to_the_audit(self):
        store = MemoryStore(clock=lambda: 10)
        with patch.object(store, "list_facts", return_value=[row("one")]):
            report = audit_store(store, withheld_values=["private one"])
        self.assertEqual([f.code for f in report.findings], ["withheld_value_recallable"])

    def test_display_label_does_not_create_a_parent_link(self):
        anonymous = row("root", deadline=5)
        del anonymous["id"]
        report = audit_records([anonymous, row("child", ["record-0"])], now=5)
        self.assertEqual(expired(report), ["record-0"])

    def test_deadline_crossed_between_export_and_list(self):
        now = [99]
        store = MemoryStore(clock=lambda: now[0])
        store.remember("s", "p", "temporary", expires_at=100)
        export = store.export

        def advance(**kwargs):
            document = export(**kwargs)
            now[0] = 100
            return document

        with patch.object(store, "export", side_effect=advance):
            report = audit_store(store)
        self.assertEqual(report.records_checked, 0)
        self.assertEqual(expired(report), [])

    def test_invalid_time_cannot_hide_a_due_record(self):
        for now in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(now=now), self.assertRaises(ValueError):
                audit_records([row("due", deadline=5)], now=now)

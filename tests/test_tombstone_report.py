import unittest

from memgate import MemoryStore, tombstone_report

NOW = 1_800_000_000.0
DAY = 86_400.0
RECORDS = [
    {"scope": "profile", "deleted_at": NOW - 10 * DAY},
    {"scope": "profile", "deleted_at": NOW - 300 * DAY},
    {"scope": "notes"},
]


class TombstoneReportTests(unittest.TestCase):
    def test_native_snapshot_counts_unique_tombstones_without_inventing_dates_or_scopes(self):
        store = MemoryStore(clock=lambda: NOW)
        empty = store.export_manifest(scope="private-view")
        self.assertEqual(tombstone_report(empty), tombstone_report([]))
        parent = store.remember("trip", "city", "Lisbon", scope="private-source")
        store.remember("flight", "arrival", "LISBON", derived_from=(parent.fact_id,))
        self.assertEqual(store.forget(parent.fact_id), 2)
        self.assertEqual(tombstone_report(store.export_manifest()).tombstones, 1)

        other = store.remember("trip", "hotel", "private-hotel")
        store.forget(other.fact_id)
        store.remember("trip", "date", "private-visible")
        document = store.export(scope="private-view")
        manifest = document["manifest"]
        self.assertEqual(manifest["counts"]["forgotten_total"], 3)
        for source in (manifest, document, [manifest], iter([document])):
            report = tombstone_report(source, now=NOW + 365 * DAY, window_days=30)
            self.assertEqual((report.tombstones, report.undated), (2, 2))
            self.assertEqual(report.by_scope, {})
            self.assertEqual(report.window_days, 30)
            self.assertEqual(report.past_window, 0)
            self.assertIsNone(report.past_window_share)
            self.assertIsNone(report.oldest_age_days)
            self.assertNotIn("private-", str(report.to_dict()) + report.to_markdown())

    def test_snapshots_cannot_be_combined_with_rows_or_other_snapshots(self):
        store = MemoryStore(clock=lambda: NOW)
        manifest = store.export_manifest()
        for rows in ([manifest, store.export()], [manifest, RECORDS[0]], [RECORDS[0], manifest]):
            with self.assertRaises(ValueError):
                tombstone_report(iter(rows))

    def test_receipts_and_audit_log_are_not_tombstones(self):
        store = MemoryStore(clock=lambda: NOW)
        store.forget(store.remember("trip", "city", "Lisbon").fact_id)
        for row in [*store.consent_receipts(), *store.audit()]:
            with self.assertRaises(ValueError):
                tombstone_report([row])

    def test_malformed_snapshot_cannot_become_a_single_undated_tombstone(self):
        valid = MemoryStore().export_manifest()
        for invalid in (
            {"manifest": None},
            {"facts": []},
            {"manifest_version": 1},
            {**valid, "manifest_version": True},
            {**valid, "manifest_version": 2},
            {**valid, "counts": []},
            {**valid, "counts": {"forgotten_total": 4}},
            *({**valid, "counts": {"tombstones": n}} for n in (True, -1, 1.5, "2", None)),
        ):
            for source in (invalid, [invalid], {"manifest": invalid}):
                with self.assertRaises(ValueError):
                    tombstone_report(source)

    def test_accumulation_shape(self):
        report = tombstone_report(RECORDS, now=NOW, window_days=180)
        self.assertEqual(report.tombstones, 3)
        self.assertEqual(report.undated, 1)
        self.assertEqual(report.by_scope, {"notes": 1, "profile": 2})
        self.assertEqual(report.past_window, 1)
        self.assertAlmostEqual(report.oldest_age_days, 300.0)

    def test_past_window_share(self):
        report = tombstone_report(RECORDS, now=NOW)
        self.assertAlmostEqual(report.past_window_share, 0.5)

    def test_no_tombstones(self):
        report = tombstone_report([], now=NOW)
        self.assertEqual(report.tombstones, 0)
        self.assertIsNone(report.past_window_share)

    def test_bad_window_rejected(self):
        with self.assertRaises(ValueError):
            tombstone_report([], now=NOW, window_days=0)

    def test_markdown_counts(self):
        self.assertIn("Tombstones: 3",
                      tombstone_report(RECORDS, now=NOW).to_markdown())


if __name__ == "__main__":
    unittest.main()

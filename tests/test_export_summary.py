import unittest

from memgate import MemoryStore, export_summary

MANIFESTS = [
    {"scope": "profile", "records": 10, "exported_at": 1},
    {"scope": "notes", "records": 30, "exported_at": 2},
    {"scope": "profile", "records": 5},
]


class ExportSummaryTests(unittest.TestCase):
    def test_store_exports_count_visible_facts_in_the_requested_scope(self):
        store = MemoryStore(clock=lambda: 0)
        store.remember("trip", "city", "private-city")
        receipt = store.remember("trip", "hotel", "private-hotel")
        store.withhold(receipt.fact_id, scope="work")
        work = store.export(scope="work")
        home = store.export(scope="home")

        report = export_summary([work["manifest"], home["manifest"]])
        self.assertEqual(report.exports, 2)
        self.assertEqual(report.by_scope, {"work": len(work["facts"]), "home": len(home["facts"])})
        self.assertEqual(report.records_exported, 3)
        self.assertEqual(report.largest_export, 2)
        self.assertEqual(report.mean_export_size, 1.5)
        self.assertEqual(report.undated, 0)
        self.assertEqual(export_summary([work, home]), report)
        self.assertNotIn("private-", str(report.to_dict()) + report.to_markdown())

    def test_mixed_formats_include_zero_and_missing_dates(self):
        empty = MemoryStore().export()["manifest"]
        undated = {**empty, "generated_at": None}
        rows = [empty, undated, {"scope": "old", "count": 3, "at": 0}]
        report = export_summary(iter(rows))
        self.assertEqual(report.by_scope, {"default": 0, "old": 3})
        self.assertEqual(report.undated, 1)
        self.assertEqual(report.mean_export_size, 1.0)

    def test_malformed_manifests_cannot_silently_become_empty_exports(self):
        for row in (
            {"manifest": None},
            {"manifest_version": 1, "records": 4},
            {"manifest_version": 2, "counts": {"visible": 1}},
            {"counts": []},
            {"counts": {"stored": 1}},
            {"counts": {"visible": True}},
            {"counts": {"visible": -1}},
            {"counts": {"visible": 0.5}},
            {},
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                export_summary([row])

    def test_movement_counts(self):
        report = export_summary(MANIFESTS)
        self.assertEqual(report.exports, 3)
        self.assertEqual(report.records_exported, 45)
        self.assertEqual(report.by_scope, {"notes": 30, "profile": 15})
        self.assertEqual(report.largest_export, 30)
        self.assertEqual(report.undated, 1)

    def test_mean_size(self):
        self.assertAlmostEqual(export_summary(MANIFESTS).mean_export_size, 15.0)

    def test_no_exports(self):
        report = export_summary([])
        self.assertEqual(report.exports, 0)
        self.assertIsNone(report.mean_export_size)

    def test_bad_count_rejected(self):
        with self.assertRaises(ValueError):
            export_summary([{"records": -1}])

    def test_markdown_counts(self):
        self.assertIn("Records exported: 45", export_summary(MANIFESTS).to_markdown())


if __name__ == "__main__":
    unittest.main()

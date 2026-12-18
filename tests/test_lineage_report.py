import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate.lineage_report import lineage_report  # noqa: E402


def record(record_id, parents=(), value="secret"):
    return {"id": record_id, "value": value, "derived_from": list(parents)}


class LineageReportTests(unittest.TestCase):
    def test_depth_roots_and_fanout(self):
        report = lineage_report([
            record("a"), record("b", ["a"]), record("c", ["b"]), record("d", ["a"]),
        ])
        self.assertEqual(report.roots, ("a",))
        self.assertEqual(report.max_depth, 2)
        self.assertEqual(report.depth_by_id["c"], 2)
        self.assertEqual(report.widest_fanout, ("a", 3))
        self.assertEqual(report.cascade_size("a"), 4)
        self.assertEqual(report.cascade_size("c"), 1)

    def test_dangling_parents_named(self):
        report = lineage_report([record("a", ["ghost"])])
        self.assertEqual(report.dangling_parents, {"a": ("ghost",)})
        self.assertEqual(report.roots, ("a",))

    def test_cycle_members_named_not_hung(self):
        report = lineage_report([record("a", ["b"]), record("b", ["a"]), record("c")])
        self.assertEqual(set(report.cycle_members), {"a", "b"})
        self.assertEqual(report.total, 3)

    def test_value_free_output(self):
        report = lineage_report([record("a"), record("b", ["a"])])
        self.assertNotIn("secret", str(report.to_dict()))
        self.assertNotIn("secret", report.to_markdown())

    def test_duplicate_ids_rejected(self):
        with self.assertRaises(ValueError):
            lineage_report([record("a"), record("a")])

    def test_empty_snapshot(self):
        report = lineage_report([])
        self.assertEqual(report.total, 0)
        self.assertEqual(report.max_depth, 0)
        self.assertIsNone(report.widest_fanout)

    def test_diamond_depth_uses_longest_path(self):
        report = lineage_report([
            record("a"), record("b", ["a"]), record("c", ["a", "b"]),
        ])
        self.assertEqual(report.depth_by_id["c"], 2)
        self.assertEqual(report.cascade_size("a"), 3)

    def test_bad_derived_from_rejected(self):
        with self.assertRaises(ValueError):
            lineage_report([{"id": "a", "derived_from": "b"}])


if __name__ == "__main__":
    unittest.main()

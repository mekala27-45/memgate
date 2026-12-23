import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate import MemoryStore  # noqa: E402
from memgate.tag_report import tag_report  # noqa: E402


def record(tags, value="secret"):
    return {"id": "x", "tags": tags, "value": value}


class TagReportTests(unittest.TestCase):
    def test_counts_untagged_and_singletons(self):
        report = tag_report([
            record(["work", "travel"]), record(["work"]), record([]),
            record(["typo-tag"]),
        ])
        self.assertEqual(report.tag_counts["work"], 2)
        self.assertEqual(report.untagged, 1)
        self.assertEqual(report.untagged_share, 0.25)
        self.assertIn("typo-tag", report.singleton_tags)

    def test_cooccurrence_pairs(self):
        report = tag_report([record(["a", "b", "c"]), record(["a", "b"])])
        self.assertEqual(report.cooccurrence["a + b"], 2)
        self.assertEqual(report.cooccurrence["a + c"], 1)

    def test_duplicate_tags_on_one_record_count_once(self):
        report = tag_report([record(["work", "work", " work "])])
        self.assertEqual(report.tag_counts, {"work": 1})

    def test_distinct_pairs_in_an_export_keep_separate_counts(self):
        store = MemoryStore(clock=lambda: 1)
        store.remember("user", "note", "secret-1", tags=["a", "b + c"])
        store.remember("user", "note", "secret-2", tags=["a + b", "c"])
        store.remember("user", "note", "secret-3", tags=["c", "a + b", "c"])
        facts = store.export()["facts"]
        report = tag_report(iter(facts))
        self.assertEqual(tag_report(reversed(facts)), report)
        self.assertEqual(report.cooccurrence, {
            'pair:["a", "b + c"]': 1,
            'pair:["a + b", "c"]': 2,
        })
        self.assertNotIn("secret", json.dumps(report.to_dict()))

    def test_pair_keys_round_trip_even_when_separators_overlap(self):
        pairs = [
            ("! +", "z"), ("!", "+ z"),
            ("pair:label", "z"), ('pair:["a", "b"]', "z"),
            ('"quoted"', "a + b"), ("C++", r"path\name"), ("a", "b"),
        ]
        report = tag_report(record(pair) for pair in pairs)
        counts = json.loads(json.dumps(report.to_dict()))["cooccurrence"]
        self.assertEqual(counts[r"C++ + path\name"], 1)
        self.assertEqual(counts["a + b"], 1)
        decoded = [
            tuple(json.loads(key[5:]) if key.startswith("pair:") else key.split(" + "))
            for key in counts
        ]
        self.assertCountEqual(decoded, pairs)

    def test_value_not_in_output(self):
        report = tag_report([record(["work"])])
        self.assertNotIn("secret", str(report.to_dict()))

    def test_empty_snapshot(self):
        report = tag_report([])
        self.assertEqual(report.total, 0)
        self.assertIsNone(report.untagged_share)

    def test_bad_tags_rejected(self):
        with self.assertRaises(ValueError):
            tag_report([{"tags": "work"}])


if __name__ == "__main__":
    unittest.main()

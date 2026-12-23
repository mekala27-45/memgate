import json
import unittest
from dataclasses import asdict

from memgate.recall_mix import recall_mix_report

OUTCOMES = [
    {"scope": "profile", "outcome": "hit"},
    {"scope": "profile", "outcome": "hit"},
    {"scope": "profile", "outcome": "miss"},
    {"scope": "notes", "outcome": "withheld"},
    {"scope": "notes", "outcome": "mystery"},
]


class RecallMixTests(unittest.TestCase):
    def test_mix_counts(self):
        report = recall_mix_report(OUTCOMES)
        self.assertEqual(report.recalls, 5)
        self.assertEqual((report.hits, report.misses, report.withheld), (2, 1, 1))
        self.assertEqual(report.by_scope["profile"]["hits"], 2)
        self.assertEqual(report.unknown_outcomes, ("unrecognized",))
        self.assertEqual(report.unknown, 1)
        self.assertEqual(report.by_scope["notes"]["unknown"], 1)

    def test_unknown_states_never_copy_payloads_or_disappear(self):
        secret = "private-note-42"
        events = [
            {"outcome": secret}, {"result": secret}, {"result": secret},
            {"outcome": ["private-note-42"]}, {"outcome": None, "result": "hit"},
            {"outcome": " "}, {}, {"result": 42}, {"result": False},
        ]
        report = recall_mix_report(iter(events))
        self.assertEqual(report.unknown, len(events))
        self.assertEqual(report.by_scope["default"]["unknown"], len(events))
        self.assertEqual(report.unknown_outcomes, ("invalid_type", "missing", "unrecognized"))
        self.assertIsNone(report.hit_rate)
        for output in (repr(report), json.dumps(asdict(report)), json.dumps(report.to_dict()),
                       report.to_markdown()):
            self.assertNotIn(secret, output.lower())

    def test_scope_identity_and_totals_survive_aliases(self):
        rows = [
            {"scope": None, "outcome": " FOUND "},
            {"scope": "default", "result": "Not_Found"},
            {"scope": "work ", "result": "BLOCKED"},
            {"scope": "work", "outcome": "miss", "result": "hit"},
            {"scope": "work", "outcome": "unknown"},
        ]
        report = recall_mix_report(rows)
        self.assertEqual(report.by_scope["default"]["hits"], 1)
        self.assertEqual(report.by_scope["name:default"]["misses"], 1)
        self.assertEqual(report.by_scope["work "]["withheld"], 1)
        self.assertEqual(report.by_scope["work"]["unknown"], 1)
        self.assertEqual(report.hit_rate, 1 / 3)
        for key in ("hits", "misses", "withheld", "unknown"):
            self.assertEqual(sum(b[key] for b in report.by_scope.values()), getattr(report, key))
        self.assertEqual(sum(sum(b.values()) for b in report.by_scope.values()), report.recalls)
        totals = recall_mix_report(rows, include_scopes=False)
        self.assertEqual(totals.by_scope, {})
        self.assertEqual(totals.to_dict(), {**report.to_dict(), "by_scope": {}})

    def test_hit_rate_excludes_withheld(self):
        self.assertAlmostEqual(recall_mix_report(OUTCOMES).hit_rate, 2 / 3)

    def test_no_decided_recalls(self):
        report = recall_mix_report([{"outcome": "withheld"}])
        self.assertIsNone(report.hit_rate)

    def test_empty_outcomes(self):
        report = recall_mix_report([])
        self.assertEqual(report.recalls, 0)

    def test_markdown_counts(self):
        self.assertIn("Withheld: 1", recall_mix_report(OUTCOMES).to_markdown())


if __name__ == "__main__":
    unittest.main()

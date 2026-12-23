import unittest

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
        self.assertEqual(report.unknown_outcomes, ("mystery",))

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

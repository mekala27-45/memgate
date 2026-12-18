import unittest

from memgate.consent_summary import consent_summary

RECEIPTS = [
    {"decision": "remember", "outcome": "stored", "count": 3},
    {"decision": "remember", "outcome": "stored", "count": 1},
    {"decision": "withhold", "outcome": "blocked", "count": 1},
    {"decision": "forget", "outcome": "deleted", "count": 2},
]


class ConsentSummaryTests(unittest.TestCase):
    def test_decision_counts(self):
        report = consent_summary(RECEIPTS)
        self.assertEqual(report.receipts, 4)
        self.assertEqual(report.by_decision["remember"], 2)
        self.assertEqual(report.facts_touched, 7)

    def test_withhold_share(self):
        self.assertAlmostEqual(consent_summary(RECEIPTS).withhold_share, 0.25)

    def test_outcome_keys_carry_decision(self):
        report = consent_summary(RECEIPTS)
        self.assertEqual(report.by_outcome["remember:stored"], 2)

    def test_unknown_decision_named(self):
        report = consent_summary([{"decision": "teleport", "count": 1}])
        self.assertEqual(report.unknown_decisions, ("teleport",))
        self.assertEqual(report.by_decision, {})

    def test_empty_chain(self):
        report = consent_summary([])
        self.assertEqual(report.receipts, 0)
        self.assertIsNone(report.withhold_share)


if __name__ == "__main__":
    unittest.main()

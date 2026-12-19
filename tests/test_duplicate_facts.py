import unittest

from memgate.duplicate_facts import duplicate_fact_report

RECORDS = [
    {"id": "a", "text": "User lives in Teaneck.", "scope": "profile"},
    {"id": "b", "text": "user lives in teaneck", "scope": "notes"},
    {"id": "c", "text": "User likes tea", "scope": "profile"},
]


class DuplicateFactTests(unittest.TestCase):
    def test_group_found_across_scopes(self):
        report = duplicate_fact_report(RECORDS)
        self.assertEqual(len(report.groups), 1)
        self.assertEqual(report.groups[0].records, ("a", "b"))
        self.assertEqual(report.groups[0].scopes, ("notes", "profile"))

    def test_duplicate_share(self):
        self.assertAlmostEqual(duplicate_fact_report(RECORDS).duplicate_share, 2 / 3)

    def test_fact_values_absent(self):
        self.assertNotIn("Teaneck", str(duplicate_fact_report(RECORDS).to_dict()))

    def test_no_duplicates(self):
        report = duplicate_fact_report([RECORDS[2]])
        self.assertEqual(report.groups, ())

    def test_empty_store(self):
        report = duplicate_fact_report([])
        self.assertEqual(report.records, 0)
        self.assertIsNone(report.duplicate_share)


if __name__ == "__main__":
    unittest.main()

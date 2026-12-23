"""Report groups must agree with exact store scope comparisons."""

import json
import unittest

from memgate import (
    MemoryStore,
    duplicate_fact_report,
    export_summary,
    forecast_expiry,
    recall_mix_report,
    record_age_report,
    scope_balance_report,
    scope_growth_report,
    tombstone_report,
)


class ScopeIdentityTests(unittest.TestCase):
    def test_export_totals_follow_actual_visibility(self):
        store = MemoryStore(clock=lambda: 1)
        item = store.remember("trip", "hotel", "private-hotel")
        store.withhold(item.fact_id, scope="work")
        store.withhold(item.fact_id, scope="default")
        docs = [store.export(scope=s) for s in ("work", " work ", None, "default")]
        self.assertEqual([len(doc["facts"]) for doc in docs], [0, 1, 1, 0])
        report = export_summary(iter(docs))
        self.assertEqual(report.by_scope, {
            "work": 0, " work ": 1, "default": 1, "name:default": 0,
        })
        self.assertEqual(report.records_exported, sum(report.by_scope.values()))
        self.assertEqual(export_summary(doc["manifest"] for doc in reversed(docs)), report)
        self.assertNotIn("private-hotel", str(report.to_dict()))

    def test_labels_are_distinct_across_reports_and_json_round_trips(self):
        scopes = (None, "default", "name:default", " work ", "work", "null", "Work")
        rows = [
            {"scope": s, "value": "private-hotel", "id": str(i), "created_at": 2}
            for i, s in enumerate(scopes)
        ]
        expected = {"default", "name:default", "name:name:default", " work ", "work", "null", "Work"}
        summaries = (
            tombstone_report(rows, now=10),
            record_age_report(rows, now=10),
            recall_mix_report({**row, "outcome": "hit"} for row in rows),
        )
        for summary in summaries:
            encoded = json.dumps(summary.to_dict(), sort_keys=True)
            self.assertNotIn("private-hotel", encoded)
            self.assertEqual(set(json.loads(encoded)["by_scope"]), expected)
        self.assertEqual(set(duplicate_fact_report(rows).groups[0].scopes), expected)
        mix = recall_mix_report([
            {"scope": "work", "outcome": "withheld"},
            {"scope": " work ", "result": "hit"},
            {"outcome": "miss"},
        ])
        self.assertEqual(mix.by_scope["work"], {
            "hits": 0, "misses": 0, "withheld": 1, "unknown": 0,
        })
        self.assertEqual(mix.by_scope[" work "]["hits"], 1)
        self.assertEqual(mix.by_scope["default"]["misses"], 1)

    def test_quota_keys_are_raw_scopes_including_none(self):
        scopes = [None, "unattributed", "default", " work ", "work", "name:work"]
        rows = [{"scope": s, "created_at": 4} for s in scopes]
        limits = {s: i + 1 for i, s in enumerate(scopes)}
        balance = scope_balance_report(
            rows, quotas={s: {"max_facts": n} for s, n in limits.items()}
        )
        self.assertEqual({s.scope: s.max_facts for s in balance.scopes}, {
            "unattributed": 1, "name:unattributed": 2, "default": 3,
            " work ": 4, "work": 5, "name:name:work": 6,
        })
        growth = scope_growth_report(rows, now=5, window_days=1, quotas=limits)
        self.assertEqual({s.scope: s.days_to_quota for s in growth.scopes}, {
            "default": 0, "unattributed": 1, "name:default": 2,
            " work ": 3, "work": 4, "name:name:work": 5,
        })

    def test_forecast_preserves_the_raw_scope_on_each_record(self):
        scopes = [None, "unattributed", "name:unattributed", "work", " work "]
        report = forecast_expiry(
            ({"id": str(i), "expires_at": 10 + i, "scope": s} for i, s in enumerate(scopes)),
            now=1,
        )
        self.assertEqual([r.scope for r in report.soonest], scopes)
        self.assertEqual(set(report.by_scope), {
            "unattributed", "name:unattributed", "name:name:unattributed", "work", " work ",
        })
        self.assertIn("(name:unattributed)", report.to_markdown())

    def test_invalid_scope_does_not_become_an_unscoped_row(self):
        for bad in ("", "  ", True, 0, ["private"]):
            with self.subTest(scope=bad), self.assertRaisesRegex(ValueError, "scope"):
                export_summary([{"scope": bad, "records": 1}])

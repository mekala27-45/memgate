"""One-shot inputs must preserve the same controls as concrete tuples."""

import tempfile
import unittest
from pathlib import Path

from memgate import MemoryStore, QuotaExceeded, UnknownFact


class RememberIterableTests(unittest.TestCase):
    def test_parent_controls_survive_a_restart(self):
        store = MemoryStore()
        parents = [store.remember("trip", key, key).fact_id for key in ("city", "date")]
        note = store.remember("trip", "note", "summary", derived_from=iter(parents))
        child = store.remember("trip", "task", "reminder", derived_from=iter([note.fact_id]))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memory.json"
            store.save(path)
            restored = MemoryStore.load(path)
        restored.withhold(parents[1], scope="work")
        self.assertIsNone(restored.get(note.fact_id, scope="work"))
        self.assertEqual(restored.search("reminder", scope="work"), [])
        self.assertEqual(restored.get(note.fact_id, scope="home")["derived_from"], parents)
        self.assertIsNotNone(restored.get(child.fact_id, scope="home"))
        self.assertEqual(restored.forget(parents[0]), 3)
        self.assertIsNone(restored.get(child.fact_id))
        self.assertEqual(restored.count(), 1)

    def test_expired_parent_removes_child(self):
        now = [1.0]
        store = MemoryStore(clock=lambda: now[0])
        parent = store.remember("a", "b", "root", expires_at=2)
        store.remember("a", "c", "leaf", derived_from=iter([parent.fact_id]))
        now[0] = 2
        self.assertEqual(store.expire_due(), 2)
        self.assertEqual(store.list_facts(), [])

    def test_tag_bytes_stay_charged_after_acceptance(self):
        store = MemoryStore()
        store.set_scope_quota("work", max_bytes=8)
        # Three content bytes plus five UTF-8 bytes in the two tags.
        tags = ["日", "é"]
        item = store.remember("a", "b", "c", tags=iter(tags), scope="work")
        self.assertEqual(store.get(item.fact_id)["tags"], tags)
        self.assertEqual(store.quota_report()["scopes"][0]["bytes"], 8)
        with self.assertRaises(QuotaExceeded):
            store.remember("x", "y", "z", scope="work")

    def test_empty_iterator_is_not_a_derived_fact(self):
        store = MemoryStore()
        store.remember("a", "b", "root", derived_from=iter(()))
        self.assertFalse(store.consent_receipts()[-1]["detail"]["derived"])
        with self.assertRaises(UnknownFact):
            store.remember("a", "b", "child", derived_from=iter(["f1", "missing"]))
        self.assertEqual(store.count(), 1)

    def test_incognito_does_not_consume_metadata(self):
        def never_read():
            raise AssertionError("read incognito metadata")
            yield

        store = MemoryStore()
        receipt = store.remember(
            "a", "b", "temporary", tags=never_read(), derived_from=never_read(), incognito=True
        )
        self.assertFalse(receipt.stored)
        self.assertEqual(store.count(), 0)

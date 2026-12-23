"""A cascade visits each reachable fact once, even after a restart."""

import json
import tempfile
import unittest
from pathlib import Path

from memgate import MemgateError, MemoryStore


class CascadeIndexTests(unittest.TestCase):
    def test_long_chain_does_not_rescan_the_store_per_generation(self):
        class CountVisits(dict):
            visits = 0

            def values(self):
                for fact in super().values():
                    self.visits += 1
                    yield fact

        # Load directly so duplicate detection on writes is outside the test.
        n = 1500
        records = [
            {"id": f"f{i}", "seq": i, "subject": "s", "predicate": "p",
             "value": str(i), "tags": [], "derived_from": [f"f{i-1}"] if i > 1 else []}
            for i in range(1, n + 1)
        ]
        store = self.load_records(records)
        store._facts = CountVisits(store._facts)
        self.assertEqual(store._dependents({"f1", "f900"}), set(store._facts))
        self.assertLessEqual(store._facts.visits, n)

    def load_records(self, records):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "store.json"
            MemoryStore().save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            data.update(facts=records, seq=len(records))
            path.write_text(json.dumps(data), encoding="utf-8")
            return MemoryStore.load(path)

    def test_reversed_records_with_cycles_and_duplicate_edges(self):
        # A hand-edited snapshot may have cycles. Neither traversal nor
        # removal can rely on the order in which facts were loaded.
        graph = {"f4": ["f2", "f1"], "f3": ["f3"], "f2": ["f1", "f1"], "f1": ["f2"]}
        store = self.load_records([
            {"id": key, "seq": int(key[1:]), "subject": "s", "predicate": "p",
             "value": key, "tags": [], "derived_from": parents}
            for key, parents in graph.items()
        ])
        store.withhold("f1", scope="work")
        self.assertEqual([row["id"] for row in store.list_facts("work")], ["f3"])
        self.assertEqual(store.forget("f2"), 3)
        self.assertEqual(store.forget("f3"), 1)

    def test_forget_unlinks_shared_child_from_surviving_parent(self):
        store = MemoryStore()
        a = store.remember("s", "p", "a").fact_id
        b = store.remember("s", "p", "b").fact_id
        c = store.remember("s", "p", "c", derived_from=[a, b, b]).fact_id
        store.remember("s", "p", "d", derived_from=[c])
        store.remember("s", "p", "e", derived_from=[b])
        store.withhold(a, scope="work")
        store.withhold(b, scope="home")
        self.assertEqual(store.count("work"), 2)
        self.assertEqual(store.count("home"), 1)
        self.assertEqual(store.forget(a), 3)
        self.assertEqual(store.count("work"), 2)
        self.assertEqual(store.count("home"), 0)
        store.release(b, scope="home")
        self.assertEqual(store.count("home"), 2)
        self.assertEqual(store.forget(b), 2)
        self.assertTrue(store.verify_consent_chain()["valid"])

    def test_expiry_on_reload_prunes_shared_branch_before_first_read(self):
        now = [100]
        store = MemoryStore(clock=lambda: now[0])
        a = store.remember("s", "p", "a", expires_at=150).fact_id
        b = store.remember("s", "p", "b").fact_id
        shared = store.remember("s", "p", "shared", derived_from=[a, b]).fact_id
        store.remember("s", "p", "leaf", derived_from=[shared])
        sibling = store.remember("s", "p", "sibling", derived_from=[b]).fact_id
        store.withhold(b, "work")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "store.json"
            store.save(path)
            now[0] = 150
            restored = MemoryStore.load(path, clock=lambda: now[0])
        self.assertEqual(restored.expire_due(), 0)
        self.assertEqual(restored.list_facts("work"), [])
        self.assertEqual([f["id"] for f in restored.list_facts("home")], [b, sibling])
        restored.release(b, "work")
        restored.remember("s", "p", "new", derived_from=[b])
        self.assertEqual(restored.forget(b), 3)
        self.assertEqual(restored.count(), 0)

    def test_regressed_sequence_cannot_replace_an_indexed_child(self):
        store = MemoryStore()
        a = store.remember("s", "p", "a").fact_id
        b = store.remember("s", "p", "b", derived_from=[a]).fact_id
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "store.json"
            store.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            data["seq"] = 1
            path.write_text(json.dumps(data), encoding="utf-8")
            restored = MemoryStore.load(path)
        with self.assertRaises(MemgateError):
            restored.remember("s", "p", "unrelated")
        self.assertEqual(restored.get(b)["value"], "b")
        self.assertEqual(restored.forget(a), 2)

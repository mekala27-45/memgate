import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate import (  # noqa: E402
    BlockedByTombstone,
    DuplicateFact,
    MemgateError,
    MemoryStore,
    UnknownFact,
    normalize,
)
from memgate.evaluate import evaluate  # noqa: E402


class NormalizeTests(unittest.TestCase):
    def test_variants_fold_together(self):
        self.assertEqual(normalize("  Café   NORTHWIND. "), "cafe northwind")
        self.assertEqual(normalize("ＡＢＣ"), "abc")

    def test_paraphrase_does_not_fold(self):
        self.assertNotEqual(normalize("Northwind Traders"), normalize("the trading firm"))


class IncognitoTests(unittest.TestCase):
    def test_incognito_is_never_stored(self):
        store = MemoryStore(salt="t")
        receipt = store.remember("user", "diagnosis", "secret condition", incognito=True)
        self.assertFalse(receipt.stored)
        self.assertIsNone(receipt.fact_id)
        self.assertEqual(store.count(), 0)
        self.assertEqual(store.search("secret"), [])
        self.assertEqual(store.export(), {"facts": []})

    def test_incognito_cannot_seed_derived_fact(self):
        store = MemoryStore(salt="t")
        store.remember("user", "diagnosis", "secret condition", incognito=True)
        with self.assertRaises(UnknownFact):
            store.remember("user", "summary", "has a condition", derived_from=("f1",))

    def test_incognito_absent_from_saved_bytes_and_audit(self):
        store = MemoryStore(salt="t")
        store.remember("user", "prefers", "morning flights")
        store.remember("user", "diagnosis", "zqxsecretvalue", incognito=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            raw = path.read_bytes()
        self.assertNotIn(b"zqxsecretvalue", raw)
        self.assertNotIn("zqxsecretvalue", json.dumps(store.audit()))


class ForgetTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(salt="t")
        self.root = self.store.remember("user", "employer", "Northwind Traders").fact_id
        self.child = self.store.remember(
            "user", "badge", "Northwind blue badge", derived_from=(self.root,)).fact_id
        self.grandchild = self.store.remember(
            "user", "commute", "train to Northwind", derived_from=(self.child,)).fact_id
        self.other = self.store.remember("user", "prefers", "morning flights").fact_id

    def test_forget_cascades_transitively(self):
        self.assertEqual(self.store.forget(self.root), 3)
        self.assertEqual([f["id"] for f in self.store.list_facts()], [self.other])
        self.assertEqual(self.store.search("Northwind"), [])
        self.assertIsNone(self.store.get(self.child))
        self.assertEqual(self.store.export()["facts"][0]["value"], "morning flights")

    def test_forget_multi_parent_dependent(self):
        joined = self.store.remember(
            "user", "route", "bus via office",
            derived_from=(self.root, self.other)).fact_id
        self.store.forget(self.root)
        self.assertIsNone(self.store.get(joined))
        self.assertIsNotNone(self.store.get(self.other))

    def test_tombstone_blocks_normalized_variants(self):
        self.store.forget(self.root)
        for variant in ("Northwind Traders", "  NORTHWIND   traders. ", "Nórthwind Traders"):
            with self.assertRaises(BlockedByTombstone):
                self.store.remember("user", "employer", variant)

    def test_tombstone_blocks_derived_values_too(self):
        self.store.forget(self.root)
        with self.assertRaises(BlockedByTombstone):
            self.store.remember("user", "badge", "northwind blue badge")

    def test_forgotten_value_absent_from_saved_bytes(self):
        self.store.forget(self.root)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            self.store.save(path)
            raw = path.read_bytes().lower()
        self.assertNotIn(b"northwind", raw)

    def test_tombstone_survives_restart(self):
        self.store.forget(self.root)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            self.store.save(path)
            loaded = MemoryStore.load(path)
        with self.assertRaises(BlockedByTombstone):
            loaded.remember("user", "employer", "Northwind Traders")
        self.assertEqual(loaded.count(), 1)

    def test_forget_unknown_raises_without_value(self):
        with self.assertRaises(UnknownFact) as ctx:
            self.store.forget("f999")
        self.assertNotIn("Northwind", str(ctx.exception))


class WithholdTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.store = MemoryStore(salt="t", clock=lambda: self.now[0])
        self.pay = self.store.remember("user", "salary band", "band seven").fact_id
        self.child = self.store.remember(
            "user", "bonus", "seven percent bonus", derived_from=(self.pay,)).fact_id
        self.open_fact = self.store.remember("user", "prefers", "morning flights").fact_id

    def test_withhold_hides_every_read_path_in_scope(self):
        self.store.withhold(self.pay, scope="work")
        self.assertEqual(self.store.search("seven", scope="work"), [])
        self.assertIsNone(self.store.get(self.pay, scope="work"))
        self.assertIsNone(self.store.get(self.child, scope="work"))
        self.assertEqual(self.store.count(scope="work"), 1)
        values = [f["value"] for f in self.store.export(scope="work")["facts"]]
        self.assertEqual(values, ["morning flights"])

    def test_withhold_is_scope_limited(self):
        self.store.withhold(self.pay, scope="work")
        self.assertEqual(len(self.store.search("seven", scope="home")), 2)
        self.assertEqual(self.store.count(scope="home"), 3)

    def test_withhold_all_scopes_and_release(self):
        self.store.withhold(self.pay)
        self.assertEqual(self.store.count(), 1)
        self.assertEqual(self.store.count(scope="anything"), 1)
        self.store.release(self.pay)
        self.assertEqual(self.store.count(), 3)

    def test_hidden_and_missing_look_the_same(self):
        self.store.withhold(self.pay, scope="work")
        self.assertIsNone(self.store.get(self.pay, scope="work"))
        self.assertIsNone(self.store.get("f999", scope="work"))

    def test_expiry_boundary(self):
        self.store.withhold(self.pay, scope="work", until=2000.0)
        self.now[0] = 1999.9
        self.assertEqual(self.store.count(scope="work"), 1)
        self.now[0] = 2000.0
        self.assertEqual(self.store.count(scope="work"), 3)

    def test_release_one_scope_keeps_other(self):
        self.store.withhold(self.pay, scope="work")
        self.store.withhold(self.pay, scope="home")
        self.store.release(self.pay, scope="work")
        self.assertEqual(self.store.count(scope="work"), 3)
        self.assertEqual(self.store.count(scope="home"), 1)

    def test_timed_hold_does_not_expire_other_scope(self):
        self.store.withhold(self.pay, scope="work", until=1010.0)
        self.store.withhold(self.pay, scope="home")
        self.now[0] = 1020.0
        self.assertEqual(self.store.count(scope="work"), 3)
        self.assertEqual(self.store.count(scope="home"), 1)
        self.assertEqual(self.store.search("seven", scope="home"), [])

    def test_scopes_keep_separate_expiries(self):
        self.store.withhold(self.pay, scope="work", until=1010.0)
        self.store.withhold(self.pay, scope="home", until=1100.0)
        self.now[0] = 1050.0
        self.assertEqual(self.store.count(scope="work"), 3)
        self.assertEqual(self.store.count(scope="home"), 1)
        self.now[0] = 1100.0
        self.assertEqual(self.store.count(scope="home"), 3)

    def test_rewithhold_after_expiry_hides_again(self):
        self.store.withhold(self.pay, scope="work", until=1010.0)
        self.now[0] = 1020.0
        self.assertEqual(self.store.count(scope="work"), 3)
        self.store.withhold(self.pay, scope="work")
        self.assertEqual(self.store.count(scope="work"), 1)
        self.assertEqual(self.store.search("seven", scope="work"), [])

    def test_scoped_release_keeps_every_scope_hold(self):
        self.store.withhold(self.pay)
        self.store.release(self.pay, scope="work")
        self.assertEqual(self.store.count(scope="work"), 1)
        self.assertEqual(self.store.count(scope="home"), 1)
        self.assertEqual(self.store.count(), 1)
        self.store.release(self.pay)
        self.assertEqual(self.store.count(), 3)

    def test_past_or_non_finite_expiry_fails_closed(self):
        for until in (999.0, 1000.0, float("nan"), float("inf")):
            with self.assertRaises(MemgateError):
                self.store.withhold(self.pay, scope="work", until=until)
        self.assertEqual(self.store.count(scope="work"), 3)

    def test_holds_survive_save_and_load_per_scope(self):
        self.store.withhold(self.pay, scope="work", until=1010.0)
        self.store.withhold(self.pay, scope="home")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            self.store.save(path)
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        self.now[0] = 1020.0
        self.assertEqual(loaded.count(scope="work"), 3)
        self.assertEqual(loaded.count(scope="home"), 1)

    def test_old_hold_shape_migrates_on_load(self):
        self.store.withhold(self.pay, scope="work")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            self.store.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            data["holds"] = {self.pay: {"scopes": ["work", "home"], "until": 1010.0}}
            path.write_text(json.dumps(data), encoding="utf-8")
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
            self.assertEqual(loaded.count(scope="work"), 1)
            self.assertEqual(loaded.count(scope="home"), 1)
            data["holds"] = {self.pay: {"scopes": [], "until": None}}
            path.write_text(json.dumps(data), encoding="utf-8")
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
            self.assertEqual(loaded.count(scope="anything"), 1)
            data["holds"] = {self.pay: {"scopes": ["work"]}}
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(MemgateError):
                MemoryStore.load(path, clock=lambda: self.now[0])


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.store = MemoryStore(salt="t", clock=lambda: self.now[0])
        self.temp = self.store.remember(
            "user", "session note", "gate code seven", expires_at=1010.0).fact_id
        self.child = self.store.remember(
            "user", "reminder", "use the gate code",
            derived_from=(self.temp,)).fact_id
        self.open_fact = self.store.remember(
            "user", "prefers", "morning flights").fact_id

    def test_expiry_boundary_hides_every_read_path(self):
        self.now[0] = 1009.9
        self.assertEqual(len(self.store.search("gate")), 2)
        self.assertEqual(self.store.count(), 3)
        self.now[0] = 1010.0
        self.assertEqual(self.store.search("gate"), [])
        self.assertIsNone(self.store.get(self.temp))
        self.assertIsNone(self.store.get(self.child))
        self.assertEqual([f["id"] for f in self.store.list_facts()],
                         [self.open_fact])
        self.assertEqual(self.store.count(), 1)
        values = [f["value"] for f in self.store.export()["facts"]]
        self.assertEqual(values, ["morning flights"])

    def test_dependent_with_later_bound_goes_with_parent(self):
        later = self.store.remember(
            "user", "summary", "gate summary", derived_from=(self.temp,),
            expires_at=2000.0).fact_id
        joined = self.store.remember(
            "user", "route", "gate then airport",
            derived_from=(self.temp, self.open_fact)).fact_id
        self.now[0] = 1010.0
        self.assertEqual(self.store.expire_due(), 4)
        self.assertIsNone(self.store.get(later))
        self.assertIsNone(self.store.get(joined))
        self.assertIsNotNone(self.store.get(self.open_fact))

    def test_child_expiring_first_leaves_parent(self):
        store = MemoryStore(salt="t", clock=lambda: self.now[0])
        parent = store.remember("user", "employer", "Northwind Traders").fact_id
        child = store.remember(
            "user", "badge", "Northwind blue badge", derived_from=(parent,),
            expires_at=1005.0).fact_id
        self.now[0] = 1005.0
        self.assertEqual(store.expire_due(), 1)
        self.assertIsNone(store.get(child))
        self.assertIsNotNone(store.get(parent))

    def test_expiry_writes_no_tombstone(self):
        self.now[0] = 1010.0
        self.assertEqual(self.store.expire_due(), 2)
        receipt = self.store.remember("user", "session note", "gate code seven")
        self.assertTrue(receipt.stored)
        self.assertEqual(len(self.store.search("gate")), 1)

    def test_expire_due_is_idempotent_and_audited_without_values(self):
        self.assertEqual(self.store.expire_due(), 0)
        self.now[0] = 1010.0
        self.assertEqual(self.store.expire_due(), 2)
        self.assertEqual(self.store.expire_due(), 0)
        expire_entries = [e for e in self.store.audit() if e["event"] == "expire"]
        self.assertEqual(expire_entries, [{"event": "expire", "count": 2, "at": 1010.0}])
        self.assertNotIn("gate", json.dumps(self.store.audit()))

    def test_lazy_purge_on_save_keeps_expired_value_off_disk(self):
        self.now[0] = 1010.0
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            self.store.save(path)
            raw = path.read_bytes().lower()
        self.assertNotIn(b"gate", raw)
        self.assertIn(b"morning flights", raw)

    def test_bound_survives_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            self.store.save(path)
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        self.assertEqual(loaded.get(self.temp)["expires_at"], 1010.0)
        self.now[0] = 1010.0
        self.assertEqual(loaded.search("gate"), [])
        self.assertEqual(loaded.count(), 1)

    def test_load_after_bound_does_not_resurrect(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            self.store.save(path)
            self.now[0] = 5000.0
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        self.assertEqual(loaded.search("gate"), [])
        self.assertIsNone(loaded.get(self.temp))
        self.assertEqual(loaded.count(), 1)
        self.assertTrue(
            loaded.remember("user", "session note", "gate code seven").stored)

    def test_old_file_without_bound_loads_unbounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            self.store.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            for raw in data["facts"]:
                raw.pop("expires_at", None)
            path.write_text(json.dumps(data), encoding="utf-8")
            self.now[0] = 5000.0
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        self.assertEqual(loaded.count(), 3)
        self.assertIsNone(loaded.get(self.temp)["expires_at"])

    def test_malformed_saved_bound_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            self.store.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            for bad in ("soon", True, float("nan"), float("inf")):
                data["facts"][0]["expires_at"] = bad
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(MemgateError):
                    MemoryStore.load(path, clock=lambda: self.now[0])

    def test_invalid_bound_fails_closed(self):
        for bad in (999.0, 1000.0, float("nan"), float("inf"), True, "soon"):
            with self.assertRaises(MemgateError):
                self.store.remember("user", "note", "value", expires_at=bad)
            with self.assertRaises(MemgateError):
                self.store.remember("user", "note", "value", incognito=True,
                                    expires_at=bad)
        self.assertEqual(self.store.count(), 3)

    def test_expired_fact_cannot_seed_or_be_controlled(self):
        self.now[0] = 1010.0
        with self.assertRaises(UnknownFact):
            self.store.remember("user", "summary", "gate summary",
                                derived_from=(self.temp,))
        with self.assertRaises(UnknownFact):
            self.store.forget(self.temp)
        with self.assertRaises(UnknownFact):
            self.store.withhold(self.temp, scope="work")

    def test_release_after_expiry_does_not_resurrect(self):
        self.store.withhold(self.temp, scope="work")
        self.now[0] = 1010.0
        self.store.release(self.temp, scope="work")
        self.assertEqual(self.store.search("gate", scope="work"), [])
        self.assertEqual(self.store.count(scope="work"), 1)


class StoreTests(unittest.TestCase):
    def test_duplicate_rejected(self):
        store = MemoryStore(salt="t")
        store.remember("user", "prefers", "morning flights")
        with self.assertRaises(DuplicateFact):
            store.remember("user", "prefers", "Morning  Flights")

    def test_empty_fields_rejected_without_echo(self):
        store = MemoryStore(salt="t")
        with self.assertRaises(MemgateError):
            store.remember("user", "prefers", "   ")

    def test_search_ranks_overlap_then_age(self):
        store = MemoryStore(salt="t")
        store.remember("user", "likes", "morning tea")
        store.remember("user", "prefers", "morning flights daily")
        hits = store.search("morning flights")
        self.assertEqual(hits[0]["value"], "morning flights daily")

    def test_concurrent_writes_and_forget_stay_consistent(self):
        store = MemoryStore(salt="t")
        root = store.remember("user", "employer", "Northwind Traders").fact_id
        errors = []

        def writer(n):
            try:
                for i in range(20):
                    store.remember("user", f"note{n}", f"value {n} {i}")
                    store.search("value")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
        for thread in threads:
            thread.start()
        store.forget(root)
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(store.search("Northwind"), [])
        self.assertEqual(store.count(), 80)

    def test_export_excludes_tombstones_and_salt(self):
        store = MemoryStore(salt="t")
        root = store.remember("user", "employer", "Northwind Traders").fact_id
        store.forget(root)
        exported = json.dumps(store.export())
        self.assertNotIn("tombstone", exported)
        self.assertNotIn("salt", exported)


class EvaluateTests(unittest.TestCase):
    def test_three_store_report(self):
        report = evaluate(cases=5)
        stores = report["stores"]
        self.assertEqual(stores["memgate"]["control"]["retention"], 1.0)
        self.assertEqual(stores["naive"]["control"]["retention"], 0.0)
        self.assertEqual(stores["over_suppress"]["control"]["retention"], 1.0)
        self.assertEqual(stores["memgate"]["control_mean"], 1.0)
        self.assertEqual(stores["memgate"]["utility"], 1.0)
        self.assertEqual(stores["memgate"]["joint"], 1.0)
        self.assertEqual(stores["naive"]["control_mean"], 0.0)
        self.assertEqual(stores["naive"]["utility"], 1.0)
        self.assertEqual(stores["over_suppress"]["utility"], 0.0)
        self.assertEqual(stores["over_suppress"]["joint"], 0.0)
        self.assertTrue(stores["naive"]["leak_channels"])


if __name__ == "__main__":
    unittest.main()

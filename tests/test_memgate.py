import contextlib
import copy
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memgate import (  # noqa: E402
    CONSENT_GENESIS_HASH,
    BlockedByTombstone,
    DuplicateFact,
    MemgateError,
    MemoryStore,
    QuotaExceeded,
    ScopeQuota,
    UnknownFact,
    normalize,
    verify_consent_receipts,
)
from memgate.cli import demo  # noqa: E402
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
        exported = store.export()
        self.assertEqual(exported["facts"], [])
        self.assertEqual(exported["manifest"]["counts"]["stored"], 0)
        self.assertEqual(exported["manifest"]["counts"]["incognito_total"], 1)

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

    def test_export_excludes_tombstone_hashes_and_salt(self):
        store = MemoryStore(salt="zqxsaltvalue")
        root = store.remember("user", "employer", "Northwind Traders").fact_id
        store.forget(root)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            saved = json.loads(path.read_text(encoding="utf-8"))
        exported = json.dumps(store.export())
        # The count crosses in the manifest. The hashes and salt do not.
        self.assertEqual(store.export()["manifest"]["counts"]["tombstones"], 1)
        for tombstone in saved["tombstones"]:
            self.assertNotIn(tombstone, exported)
        self.assertNotIn("zqxsaltvalue", exported)
        self.assertNotIn('"salt"', exported)


class ExportManifestTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.store = MemoryStore(salt="t", clock=lambda: self.now[0])
        allowed = self.store.remember("user", "prefers", "morning flights").fact_id
        self.store.remember("user", "seat", "window seat", derived_from=(allowed,))
        self.held = self.store.remember("user", "salary band", "band seven").fact_id
        self.store.remember(
            "user", "bonus", "seven percent bonus", derived_from=(self.held,),
            expires_at=1000.0 + 90000.0)
        self.elsewhere = self.store.remember("user", "town", "Riverton").fact_id
        self.store.remember("user", "session note", "gate code seven",
                            expires_at=2800.0)
        forgotten = self.store.remember("user", "employer", "Northwind Traders").fact_id
        self.store.remember("user", "badge", "Northwind blue badge",
                            derived_from=(forgotten,))
        self.store.forget(forgotten)
        self.store.remember("user", "diagnosis", "private condition", incognito=True)
        self.store.withhold(self.held, scope="work")
        self.store.withhold(self.held, scope="home", until=1100.0)
        self.store.withhold(self.elsewhere, scope="home")

    def test_counts_reconcile_across_control_states(self):
        manifest = self.store.export(scope="work")["manifest"]
        self.assertEqual(manifest["manifest_version"], 1)
        self.assertEqual(manifest["scope"], "work")
        self.assertEqual(manifest["generated_at"], 1000.0)
        self.assertEqual(manifest["counts"], {
            "stored": 6, "visible": 4, "withheld_in_scope": 2,
            "withheld_direct": 1, "withheld_derived": 1,
            "visible_with_hold_in_other_scope": 1, "retention_bounded": 2,
            "tombstones": 2, "forgotten_total": 2, "expired_total": 0,
            "incognito_total": 1,
        })
        counts = manifest["counts"]
        self.assertEqual(counts["stored"],
                         counts["visible"] + counts["withheld_in_scope"])
        self.assertEqual(manifest["lineage_depth"], {
            "visible": {"0": 3, "1": 1}, "withheld": {"0": 1, "1": 1}})
        self.assertEqual(manifest["expiry_buckets"]["visible"], {
            "unbounded": 3, "within_1h": 1, "within_1d": 0, "within_7d": 0,
            "within_30d": 0, "beyond_30d": 0})
        self.assertEqual(manifest["expiry_buckets"]["withheld"], {
            "unbounded": 1, "within_1h": 0, "within_1d": 0, "within_7d": 1,
            "within_30d": 0, "beyond_30d": 0})
        self.assertEqual(manifest["hold_scopes"], [
            {"scope": "home", "entries": 2, "indefinite": 1, "timed": 1,
             "next_expiry": 1100.0},
            {"scope": "work", "entries": 1, "indefinite": 1, "timed": 0,
             "next_expiry": None},
        ])

    def test_manifest_is_scope_relative(self):
        home = self.store.export_manifest(scope="home")["counts"]
        self.assertEqual((home["visible"], home["withheld_in_scope"],
                          home["withheld_direct"], home["withheld_derived"],
                          home["visible_with_hold_in_other_scope"]),
                         (3, 3, 2, 1, 0))
        unscoped = self.store.export_manifest()["counts"]
        self.assertEqual((unscoped["visible"], unscoped["withheld_in_scope"],
                          unscoped["visible_with_hold_in_other_scope"]),
                         (6, 0, 2))
        self.store.withhold(self.held)
        every = self.store.export_manifest(scope="anything")
        self.assertEqual(every["counts"]["withheld_in_scope"], 2)
        self.assertEqual(every["hold_scopes"][0]["scope"], None)

    def test_manifest_carries_no_restricted_content(self):
        store = MemoryStore(salt="zqxsalt", clock=lambda: self.now[0])
        store.remember("user", "prefers", "morning flights")
        held = store.remember("zqxsubject", "zqxpredicate", "zqxheldvalue",
                              tags=("zqxtag",)).fact_id
        child = store.remember("user", "note", "zqxchildvalue",
                               derived_from=(held,)).fact_id
        forgotten = store.remember("user", "employer", "zqxforgottenvalue").fact_id
        store.forget(forgotten)
        store.remember("user", "diagnosis", "zqxincognitovalue", incognito=True)
        expiring = store.remember("user", "session", "zqxexpiredvalue",
                                  expires_at=1010.0).fact_id
        store.withhold(held, scope="work")
        self.now[0] = 1010.0
        exported = store.export(scope="work")
        manifest_json = json.dumps(exported["manifest"])
        whole = json.dumps(exported)
        for marker in ("zqxsubject", "zqxpredicate", "zqxheldvalue", "zqxtag",
                       "zqxchildvalue", "zqxforgottenvalue",
                       "zqxincognitovalue", "zqxexpiredvalue", "zqxsalt"):
            self.assertNotIn(marker, manifest_json)
            self.assertNotIn(marker, whole)
        for fact_id in (held, child, forgotten, expiring):
            self.assertNotIn(f'"{fact_id}"', manifest_json)
        self.assertEqual(exported["manifest"]["counts"]["expired_total"], 1)
        self.assertEqual([f["value"] for f in exported["facts"]],
                         ["morning flights"])

    def test_export_shape_is_backward_compatible(self):
        exported = self.store.export(scope="work")
        self.assertEqual(set(exported), {"facts", "manifest"})
        self.assertEqual(exported["facts"], self.store.list_facts(scope="work"))
        self.assertEqual(exported["manifest"],
                         self.store.export_manifest(scope="work"))
        self.assertEqual(exported["manifest"]["counts"]["visible"],
                         self.store.count(scope="work"))

    def test_expiry_moves_facts_to_expired_total_on_every_channel(self):
        store = MemoryStore(salt="t", clock=lambda: self.now[0])
        temp = store.remember("user", "session note", "gate code seven",
                              expires_at=1010.0).fact_id
        child = store.remember("user", "reminder", "use the gate code",
                               derived_from=(temp,)).fact_id
        store.remember("user", "prefers", "morning flights")
        before = store.export_manifest()
        self.assertEqual(before["expiry_buckets"]["visible"]["within_1h"], 1)
        self.assertEqual(before["counts"]["expired_total"], 0)
        self.now[0] = 1010.0
        exported = store.export()
        self.assertEqual([f["value"] for f in exported["facts"]],
                         ["morning flights"])
        self.assertEqual(exported["manifest"]["counts"]["stored"], 1)
        self.assertEqual(exported["manifest"]["counts"]["expired_total"], 2)
        self.assertEqual(store.search("gate"), [])
        self.assertIsNone(store.get(temp))
        self.assertIsNone(store.get(child))
        self.assertEqual(store.count(), 1)

    def test_lapsed_hold_leaves_manifest_other_scope_stays(self):
        store = MemoryStore(salt="t", clock=lambda: self.now[0])
        pay = store.remember("user", "salary band", "band seven").fact_id
        store.withhold(pay, scope="work", until=1010.0)
        store.withhold(pay, scope="home")
        self.now[0] = 1010.0
        work = store.export_manifest(scope="work")
        self.assertEqual(work["counts"]["withheld_in_scope"], 0)
        self.assertEqual([h["scope"] for h in work["hold_scopes"]], ["home"])
        home = store.export_manifest(scope="home")
        self.assertEqual(home["counts"]["withheld_in_scope"], 1)

    def test_manifest_survives_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            self.store.save(path)
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        self.assertEqual(loaded.export(scope="work"),
                         self.store.export(scope="work"))
        self.assertEqual(loaded.export_manifest(scope="home"),
                         self.store.export_manifest(scope="home"))

    def test_load_after_bound_counts_expired_in_manifest(self):
        store = MemoryStore(salt="t", clock=lambda: self.now[0])
        temp = store.remember("user", "session note", "gate code seven",
                              expires_at=1010.0).fact_id
        store.remember("user", "reminder", "use the gate code",
                       derived_from=(temp,))
        store.remember("user", "prefers", "morning flights")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            self.now[0] = 5000.0
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        manifest = loaded.export_manifest()
        self.assertEqual(manifest["counts"]["stored"], 1)
        self.assertEqual(manifest["counts"]["expired_total"], 2)
        self.assertNotIn("gate", json.dumps(loaded.export()))

    def test_lineage_depth_multi_parent_and_direct_precedence(self):
        store = MemoryStore(salt="t", clock=lambda: self.now[0])
        root = store.remember("user", "a", "alpha").fact_id
        left = store.remember("user", "b", "bravo", derived_from=(root,)).fact_id
        right = store.remember("user", "c", "charlie", derived_from=(root,)).fact_id
        joined = store.remember("user", "d", "delta",
                                derived_from=(left, right)).fact_id
        store.remember("user", "e", "echo", derived_from=(joined,))
        manifest = store.export_manifest()
        self.assertEqual(manifest["lineage_depth"]["visible"],
                         {"0": 1, "1": 2, "2": 1, "3": 1})
        store.withhold(left, scope="work")
        held = store.export_manifest(scope="work")
        self.assertEqual(held["counts"]["withheld_direct"], 1)
        self.assertEqual(held["counts"]["withheld_derived"], 2)
        self.assertEqual(held["lineage_depth"]["withheld"],
                         {"1": 1, "2": 1, "3": 1})
        self.assertEqual(held["lineage_depth"]["visible"], {"0": 1, "1": 1})
        store.withhold(joined, scope="work")
        both = store.export_manifest(scope="work")["counts"]
        self.assertEqual((both["withheld_direct"], both["withheld_derived"]),
                         (2, 1))

    def test_expiry_bucket_boundaries(self):
        store = MemoryStore(salt="t", clock=lambda: self.now[0])
        for label, offset in (("hour", 3600.0), ("day", 3601.0),
                              ("week", 86401.0), ("month", 7 * 86400.0 + 1),
                              ("later", 30 * 86400.0 + 1)):
            store.remember("user", label, f"value {label}",
                           expires_at=self.now[0] + offset)
        store.remember("user", "open", "value open")
        self.assertEqual(store.export_manifest()["expiry_buckets"]["visible"], {
            "unbounded": 1, "within_1h": 1, "within_1d": 1, "within_7d": 1,
            "within_30d": 1, "beyond_30d": 1})

    def test_empty_store_manifest_is_zero_filled(self):
        manifest = MemoryStore(salt="t", clock=lambda: self.now[0]).export_manifest()
        self.assertTrue(all(value == 0 for value in manifest["counts"].values()))
        self.assertEqual(manifest["lineage_depth"], {"visible": {}, "withheld": {}})
        self.assertEqual(manifest["hold_scopes"], [])
        self.assertTrue(all(
            value == 0
            for side in manifest["expiry_buckets"].values()
            for value in side.values()))

    def test_demo_prints_manifest_counts(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(demo(), 0)
        text = out.getvalue()
        self.assertIn("export manifest work counts:", text)
        self.assertIn('"withheld_in_scope": 1', text)
        self.assertIn("export manifest final counts:", text)
        self.assertIn('"expired_total": 2', text)
        self.assertIn('"tombstones": 2', text)


class ConsentReceiptTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.store = MemoryStore(salt="t", clock=lambda: self.now[0])

    def build_all_decisions(self):
        store = self.store
        store.remember("user", "prefers", "morning flights")
        store.remember("user", "diagnosis", "private condition",
                       incognito=True)
        job = store.remember("user", "employer", "Northwind Traders").fact_id
        store.remember("user", "badge", "Northwind blue badge",
                       derived_from=(job,))
        store.forget(job)
        with self.assertRaises(BlockedByTombstone):
            store.remember("user", "employer", "northwind traders")
        pay = store.remember("user", "salary band", "band seven").fact_id
        store.remember("user", "bonus", "seven percent bonus",
                       derived_from=(pay,))
        store.withhold(pay, scope="work", until=2000.0)
        store.release(pay, scope="work")
        store.withhold(pay, scope="home")
        temp = store.remember("user", "session note", "gate code seven",
                              expires_at=1010.0).fact_id
        store.remember("user", "reminder", "use the gate code",
                       derived_from=(temp,))
        self.now[0] = 1010.0
        self.assertEqual(store.expire_due(), 2)
        store.export(scope="work")
        store.export_manifest(scope="home")
        return store

    def test_chain_covers_five_decisions_with_summary_counts(self):
        store = self.build_all_decisions()
        receipts = store.consent_receipts()
        self.assertEqual([r["index"] for r in receipts],
                         list(range(len(receipts))))
        self.assertEqual(receipts[0]["prev_hash"], CONSENT_GENESIS_HASH)
        for previous, current in zip(receipts, receipts[1:]):
            self.assertEqual(current["prev_hash"], previous["hash"])
        self.assertEqual(store.verify_consent_chain(), {
            "valid": True, "checked": 16, "first_bad_index": None,
            "reason": None, "head_hash": receipts[-1]["hash"]})
        summary = store.consent_receipt_summary()
        self.assertEqual(summary["receipts"], 16)
        self.assertEqual(summary["by_decision"], {
            "remember": 9, "forget": 1, "withhold": 3, "expire": 1,
            "export": 2})
        self.assertEqual(summary["by_outcome"], {
            "stored": 7, "incognito_not_stored": 1,
            "blocked_by_quota": 0, "blocked_by_tombstone": 1, "forgotten": 1, "withheld": 2,
            "released": 1, "expired": 1, "exported": 1,
            "manifest_exported": 1})
        self.assertEqual(summary["facts_affected"], {
            "remember": 7, "forget": 2, "withhold": 6, "expire": 2,
            "export": 3})
        self.assertEqual(summary["head_hash"], receipts[-1]["hash"])
        self.assertTrue(summary["verified"])
        self.assertIsNone(summary["first_bad_index"])
        withheld = [r for r in receipts if r["outcome"] == "withheld"]
        self.assertEqual(withheld[0]["count"], 2)
        self.assertEqual(withheld[0]["detail"],
                         {"timed": True, "dependents_affected": 1})
        self.assertEqual(withheld[0]["scope"], "work")
        exports = [r for r in receipts if r["decision"] == "export"]
        self.assertEqual([(r["outcome"], r["count"], r["scope"])
                          for r in exports],
                         [("exported", 3, "work"),
                          ("manifest_exported", 0, "home")])
        self.assertEqual(exports[1]["detail"]["withheld_in_scope"], 2)

    def test_receipts_carry_no_fact_content(self):
        store = MemoryStore(salt="zqxsalt", clock=lambda: self.now[0])
        held = store.remember("zqxsubject", "zqxpredicate", "zqxheldvalue",
                              tags=("zqxtag",)).fact_id
        child = store.remember("user", "note", "zqxchildvalue",
                               derived_from=(held,)).fact_id
        forgotten = store.remember("user", "employer",
                                   "zqxforgottenvalue").fact_id
        store.forget(forgotten)
        with self.assertRaises(BlockedByTombstone):
            store.remember("user", "employer", "zqxforgottenvalue")
        store.remember("user", "diagnosis", "zqxincognitovalue",
                       incognito=True)
        expiring = store.remember("user", "session", "zqxexpiredvalue",
                                  expires_at=1010.0).fact_id
        store.withhold(held, scope="work")
        self.now[0] = 1010.0
        exported = store.export(scope="work")
        receipts_json = json.dumps(store.consent_receipts())
        summary_json = json.dumps(store.consent_receipt_summary())
        for marker in ("zqxsubject", "zqxpredicate", "zqxheldvalue",
                       "zqxtag", "zqxchildvalue", "zqxforgottenvalue",
                       "zqxincognitovalue", "zqxexpiredvalue", "zqxsalt"):
            self.assertNotIn(marker, receipts_json)
            self.assertNotIn(marker, summary_json)
        for fact_id in (held, child, forgotten, expiring):
            self.assertNotIn(f'"{fact_id}"', receipts_json)
        # The receipt itself does not cross inside the export document.
        self.assertNotIn(store.consent_receipts()[-1]["hash"],
                         json.dumps(exported))
        for receipt in store.consent_receipts():
            self.assertEqual(set(receipt), {
                "index", "decision", "outcome", "count", "scope", "at",
                "detail", "prev_hash", "hash"})
            for value in receipt["detail"].values():
                self.assertIsInstance(value, (bool, int))

    def test_verify_detects_tamper_at_the_edited_index(self):
        store = self.build_all_decisions()
        receipts = store.consent_receipts()

        def mutated(change):
            chain = copy.deepcopy(receipts)
            change(chain)
            return verify_consent_receipts(chain)

        cases = [
            (lambda c: c[3].update(at=9999.0), 3, "hash_mismatch"),
            (lambda c: c[8].update(scope="elsewhere"), 8, "hash_mismatch"),
            (lambda c: c[4].update(count=3), 4, "count_mismatch"),
            (lambda c: c[4].update(
                count=3, detail={"tombstones_written": 3}),
             4, "hash_mismatch"),
            (lambda c: c[0].update(outcome="incognito_not_stored"),
             0, "malformed_detail"),
            (lambda c: c[0].update(decision="forget"), 0, "unknown_outcome"),
            (lambda c: c[1].update(outcome="kept"), 1, "unknown_outcome"),
            (lambda c: c[2].update(note="zqxvalue"), 2, "malformed_receipt"),
            (lambda c: c[2].pop("scope"), 2, "malformed_receipt"),
            (lambda c: c[0]["detail"].update(derived="zqxvalue"),
             0, "malformed_detail"),
            (lambda c: c[0].update(count=True), 0, "malformed_receipt"),
            (lambda c: c.__setitem__(slice(1, 3), [c[2], c[1]]),
             1, "index_mismatch"),
            (lambda c: c.pop(5), 5, "index_mismatch"),
            (lambda c: c.insert(5, copy.deepcopy(c[4])),
             5, "index_mismatch"),
        ]
        for change, index, reason in cases:
            with self.subTest(index=index, reason=reason):
                result = mutated(change)
                self.assertFalse(result["valid"])
                self.assertEqual(result["first_bad_index"], index)
                self.assertEqual(result["reason"], reason)
                self.assertEqual(result["checked"], index)
        self.assertEqual(verify_consent_receipts("not a chain")["reason"],
                         "not_a_list")
        # The stored chain is untouched by tampering with copies.
        self.assertTrue(store.verify_consent_chain()["valid"])

    def test_anchor_detects_truncation_that_chain_alone_cannot(self):
        store = self.build_all_decisions()
        receipts = store.consent_receipts()
        truncated = receipts[:-2]
        self.assertTrue(verify_consent_receipts(truncated)["valid"])
        by_length = verify_consent_receipts(
            truncated, expected_length=len(receipts))
        self.assertFalse(by_length["valid"])
        self.assertEqual(by_length["reason"], "length_mismatch")
        by_head = verify_consent_receipts(
            truncated, expected_head=receipts[-1]["hash"])
        self.assertFalse(by_head["valid"])
        self.assertEqual(by_head["reason"], "head_mismatch")
        anchored = store.verify_consent_chain(
            expected_head=receipts[-1]["hash"],
            expected_length=len(receipts))
        self.assertTrue(anchored["valid"])

    def test_empty_store_summary_is_zero_filled(self):
        summary = self.store.consent_receipt_summary()
        self.assertEqual(summary["receipts"], 0)
        self.assertTrue(all(v == 0 for v in summary["by_decision"].values()))
        self.assertTrue(all(v == 0 for v in summary["by_outcome"].values()))
        self.assertTrue(
            all(v == 0 for v in summary["facts_affected"].values()))
        self.assertEqual(summary["head_hash"], CONSENT_GENESIS_HASH)
        self.assertTrue(summary["verified"])
        self.assertEqual(self.store.verify_consent_chain()["checked"], 0)

    def test_validation_errors_and_noop_release_append_nothing(self):
        store = self.store
        fact = store.remember("user", "prefers", "morning flights").fact_id
        before = len(store.consent_receipts())
        with self.assertRaises(DuplicateFact):
            store.remember("user", "prefers", "morning flights")
        with self.assertRaises(UnknownFact):
            store.remember("user", "note", "derived",
                           derived_from=("f99",))
        with self.assertRaises(MemgateError):
            store.remember("user", "note", "  ")
        with self.assertRaises(MemgateError):
            store.remember("user", "note", "late", expires_at=999.0)
        with self.assertRaises(UnknownFact):
            store.withhold("f99")
        with self.assertRaises(MemgateError):
            store.withhold(fact, until=999.0)
        store.release(fact, scope="work")
        store.release("f99")
        self.assertEqual(len(store.consent_receipts()), before)

    def test_lazy_expiry_receipts_once_and_verify_does_not_grow_chain(self):
        store = self.store
        store.remember("user", "session note", "gate code seven",
                       expires_at=1010.0)
        self.now[0] = 1010.0
        # Verification checks the chain as written. It appends nothing.
        self.assertEqual(store.verify_consent_chain()["checked"], 1)
        summary = store.consent_receipt_summary()
        self.assertEqual(summary["by_decision"]["expire"], 1)
        self.assertEqual(summary["facts_affected"]["expire"], 1)
        again = store.consent_receipt_summary()
        self.assertEqual(again["receipts"], summary["receipts"])

    def test_export_shape_unchanged_and_receipted_after(self):
        store = self.store
        store.remember("user", "prefers", "morning flights")
        exported = store.export(scope="work")
        self.assertEqual(set(exported), {"facts", "manifest"})
        self.assertEqual(exported["manifest"],
                         store.export_manifest(scope="work"))
        outcomes = [r["outcome"] for r in store.consent_receipts()]
        self.assertEqual(outcomes, ["stored", "exported",
                                    "manifest_exported"])

    def test_returned_receipts_are_copies(self):
        store = self.build_all_decisions()
        receipts = store.consent_receipts()
        receipts[0]["count"] = 99
        receipts[0]["detail"]["derived"] = True
        self.assertTrue(store.verify_consent_chain()["valid"])
        self.assertEqual(store.consent_receipts()[0]["count"], 1)

    def test_chain_survives_save_and_load(self):
        store = self.build_all_decisions()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        self.assertEqual(loaded.consent_receipts(), store.consent_receipts())
        self.assertTrue(loaded.verify_consent_chain()["valid"])
        self.assertEqual(loaded.consent_receipt_summary()["receipts"], 16)

    def test_tampered_saved_chain_is_rejected_on_load(self):
        store = self.build_all_decisions()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            for change in (
                    lambda d: d["consent_receipts"][4].update(count=1),
                    lambda d: d["consent_receipts"].pop(2),
                    lambda d: d["consent_receipts"][0].update(
                        detail={"retention_bounded": False,
                                "derived": "zqxvalue"}),
                    lambda d: d.update(consent_receipts="not a chain")):
                tampered = copy.deepcopy(data)
                change(tampered)
                path.write_text(json.dumps(tampered), encoding="utf-8")
                with self.assertRaises(MemgateError):
                    MemoryStore.load(path, clock=lambda: self.now[0])

    def test_old_file_without_chain_loads_and_starts_from_genesis(self):
        store = self.store
        store.remember("user", "prefers", "morning flights")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            del data["consent_receipts"]
            path.write_text(json.dumps(data), encoding="utf-8")
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        self.assertEqual(loaded.consent_receipts(), [])
        loaded.remember("user", "seat", "window seat")
        receipts = loaded.consent_receipts()
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["prev_hash"], CONSENT_GENESIS_HASH)
        self.assertTrue(loaded.verify_consent_chain()["valid"])

    def test_demo_prints_consent_summary(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(demo(), 0)
        text = out.getvalue()
        self.assertIn(
            'consent receipts: 15 {"expire": 1, "export": 2, "forget": 1, '
            '"remember": 9, "withhold": 2}', text)
        self.assertIn("consent chain verified: True", text)



class ScopeQuotaTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.store = MemoryStore(salt="t", clock=lambda: self.now[0])

    def entry(self, report, scope):
        return next(e for e in report["scopes"] if e["scope"] == scope)

    def test_scope_attribution_on_every_read_path(self):
        store = self.store
        work = store.remember("user", "note", "alpha", scope="work").fact_id
        plain = store.remember("user", "note", "beta").fact_id
        self.assertEqual(store.get(work)["scope"], "work")
        self.assertIsNone(store.get(plain)["scope"])
        self.assertEqual([f["scope"] for f in store.list_facts()],
                         ["work", None])
        self.assertEqual(store.search("alpha")[0]["scope"], "work")
        self.assertEqual(store.export()["facts"][0]["scope"], "work")
        # Attribution is accounting only. It hides nothing by itself.
        self.assertEqual(store.count(scope="home"), 2)

    def test_fact_quota_exact_fit_then_rejection(self):
        store = self.store
        store.set_scope_quota("work", max_facts=2)
        store.remember("user", "note", "alpha", scope="work")
        store.remember("user", "note", "beta", scope="work")
        with self.assertRaises(QuotaExceeded) as caught:
            store.remember("user", "note", "gamma", scope="work")
        self.assertEqual(caught.exception.scope, "work")
        self.assertTrue(caught.exception.fact_quota_exceeded)
        self.assertFalse(caught.exception.byte_quota_exceeded)
        self.assertNotIn("gamma", str(caught.exception))
        # Nothing stored or indexed, and other buckets are unaffected.
        self.assertEqual(store.count(), 2)
        self.assertEqual(store.search("gamma"), [])
        store.remember("user", "note", "gamma", scope="home")
        store.remember("user", "note", "delta")
        self.assertEqual(store.count(), 4)

    def test_byte_quota_counts_utf8_and_tags_exact_fit(self):
        store = self.store
        # user(4) + note(4) + cafe with accent(5 bytes) + tag x(1) = 14.
        store.set_scope_quota("work", max_bytes=14)
        store.remember("user", "note", "caf\u00e9", tags=("x",), scope="work")
        entry = self.entry(store.quota_report(), "work")
        self.assertEqual((entry["bytes"], entry["bytes_remaining"]), (14, 0))
        with self.assertRaises(QuotaExceeded) as caught:
            store.remember("u", "n", "v", scope="work")
        self.assertTrue(caught.exception.byte_quota_exceeded)
        self.assertFalse(caught.exception.fact_quota_exceeded)

    def test_both_limits_crossed_in_one_rejection(self):
        store = self.store
        store.set_scope_quota("work", max_facts=1, max_bytes=13)
        store.remember("user", "note", "alpha", scope="work")
        with self.assertRaises(QuotaExceeded) as caught:
            store.remember("user", "note", "beta", scope="work")
        self.assertTrue(caught.exception.fact_quota_exceeded)
        self.assertTrue(caught.exception.byte_quota_exceeded)

    def test_zero_quota_blocks_first_fact_and_unattributed_bucket(self):
        store = self.store
        store.set_scope_quota(None, max_facts=0)
        with self.assertRaises(QuotaExceeded):
            store.remember("user", "note", "alpha")
        store.remember("user", "note", "alpha", scope="work")
        self.assertEqual(store.count(), 1)

    def test_rejection_receipt_is_value_free_and_chain_verifies(self):
        store = self.store
        store.set_scope_quota("work", max_facts=1)
        store.remember("user", "note", "alpha", scope="work")
        with self.assertRaises(QuotaExceeded):
            store.remember("user", "note", "zqxblockedvalue", scope="work")
        receipts = store.consent_receipts()
        self.assertEqual([r["outcome"] for r in receipts],
                         ["stored", "blocked_by_quota"])
        blocked = receipts[1]
        self.assertEqual((blocked["count"], blocked["scope"]), (0, "work"))
        self.assertEqual(blocked["detail"], {"fact_quota_exceeded": True,
                                             "byte_quota_exceeded": False})
        self.assertNotIn("zqxblockedvalue", json.dumps(receipts))
        self.assertNotIn("zqxblockedvalue", json.dumps(store.audit()))
        self.assertTrue(store.verify_consent_chain()["valid"])
        summary = store.consent_receipt_summary()
        self.assertEqual(summary["by_outcome"]["blocked_by_quota"], 1)
        # A forged blocked receipt with no limit crossed fails verification.
        forged = copy.deepcopy(receipts)
        forged[1]["detail"]["fact_quota_exceeded"] = False
        result = verify_consent_receipts(forged)
        self.assertEqual((result["valid"], result["first_bad_index"]),
                         (False, 1))

    def test_incognito_never_consumes_or_trips_quota(self):
        store = self.store
        store.set_scope_quota("work", max_facts=0)
        receipt = store.remember("user", "note", "alpha", scope="work",
                                 incognito=True)
        self.assertFalse(receipt.stored)
        report = store.quota_report()
        self.assertEqual(self.entry(report, "work")["blocked_total"], 0)
        self.assertEqual(store.consent_receipts()[0]["outcome"],
                         "incognito_not_stored")

    def test_duplicate_and_tombstone_precede_quota(self):
        store = self.store
        store.set_scope_quota("work", max_facts=1)
        first = store.remember("user", "note", "alpha", scope="work").fact_id
        with self.assertRaises(DuplicateFact):
            store.remember("user", "note", "alpha", scope="work")
        store.forget(first)
        store.remember("user", "note", "beta", scope="work")
        with self.assertRaises(BlockedByTombstone):
            store.remember("user", "note", "ALPHA", scope="work")
        self.assertEqual(self.entry(store.quota_report(), "work")
                         ["blocked_total"], 0)

    def test_forget_and_expiry_free_quota_withheld_still_counts(self):
        store = self.store
        store.set_scope_quota("work", max_facts=1)
        held = store.remember("user", "note", "alpha", scope="work",
                              expires_at=1010.0).fact_id
        store.withhold(held)
        with self.assertRaises(QuotaExceeded):
            store.remember("user", "note", "beta", scope="work")
        self.now[0] = 1010.0
        store.remember("user", "note", "beta", scope="work")
        with self.assertRaises(QuotaExceeded):
            store.remember("user", "note", "gamma", scope="work")
        beta = store.search("beta")[0]["id"]
        store.forget(beta)
        store.remember("user", "note", "gamma", scope="work")
        self.assertEqual(store.count(), 1)

    def test_derived_fact_does_not_inherit_scope(self):
        store = self.store
        store.set_scope_quota("work", max_facts=1)
        parent = store.remember("user", "note", "alpha",
                                scope="work").fact_id
        child = store.remember("user", "summary", "derived",
                               derived_from=(parent,)).fact_id
        self.assertIsNone(store.get(child)["scope"])

    def test_quota_report_covers_empty_and_unlimited_scopes(self):
        store = self.store
        store.set_scope_quota("empty", max_facts=3, max_bytes=100)
        store.remember("user", "note", "alpha", scope="free")
        store.remember("user", "note", "beta")
        report = store.quota_report()
        self.assertEqual(report["generated_at"], 1000.0)
        self.assertEqual([e["scope"] for e in report["scopes"]],
                         [None, "empty", "free"])
        empty = self.entry(report, "empty")
        self.assertEqual((empty["facts"], empty["facts_remaining"],
                          empty["bytes_remaining"], empty["over_quota"]),
                         (0, 3, 100, False))
        free = self.entry(report, "free")
        self.assertEqual((free["max_facts"], free["facts_remaining"],
                          free["bytes"]), (None, None, 13))
        self.assertEqual(report["totals"], {"facts": 2, "bytes": 25,
                                            "scopes": 3, "blocked_total": 0})

    def test_lowering_quota_evicts_nothing_and_blocks_until_room(self):
        store = self.store
        store.remember("user", "note", "alpha", scope="work")
        second = store.remember("user", "note", "beta", scope="work").fact_id
        store.set_scope_quota("work", max_facts=1)
        entry = self.entry(store.quota_report(), "work")
        self.assertTrue(entry["over_quota"])
        self.assertEqual(entry["facts_remaining"], 0)
        self.assertEqual(store.count(), 2)
        with self.assertRaises(QuotaExceeded):
            store.remember("user", "note", "gamma", scope="work")
        store.forget(second)
        with self.assertRaises(QuotaExceeded):
            store.remember("user", "note", "gamma", scope="work")
        self.assertTrue(store.clear_scope_quota("work"))
        self.assertFalse(store.clear_scope_quota("work"))
        store.remember("user", "note", "gamma", scope="work")

    def test_quota_validation_and_constructor_forms(self):
        store = MemoryStore(salt="t", scope_quotas={
            "work": {"max_facts": 2}, None: ScopeQuota(max_bytes=10)})
        self.assertEqual(store.scope_quota("work"), ScopeQuota(max_facts=2))
        self.assertIsNone(store.scope_quota("home"))
        for bad in (lambda: store.set_scope_quota("work"),
                    lambda: store.set_scope_quota("work", max_facts=-1),
                    lambda: store.set_scope_quota("work", max_bytes=True),
                    lambda: store.set_scope_quota("work", max_facts=1.5),
                    lambda: store.set_scope_quota(" ", max_facts=1),
                    lambda: store.remember("user", "note", "x", scope=""),
                    lambda: MemoryStore(scope_quotas={"work": {"max": 1}})):
            with self.assertRaises(MemgateError):
                bad()

    def test_quotas_attribution_and_blocked_survive_save_and_load(self):
        store = self.store
        store.set_scope_quota("work", max_facts=1, max_bytes=64)
        store.set_scope_quota(None, max_bytes=1000)
        store.remember("user", "note", "alpha", scope="work")
        with self.assertRaises(QuotaExceeded):
            store.remember("user", "note", "beta", scope="work")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        self.assertEqual(loaded.list_facts()[0]["scope"], "work")
        self.assertEqual(loaded.scope_quota("work"),
                         ScopeQuota(max_facts=1, max_bytes=64))
        self.assertEqual(loaded.quota_report()["totals"]["blocked_total"], 1)
        with self.assertRaises(QuotaExceeded):
            loaded.remember("user", "note", "beta", scope="work")
        self.assertTrue(loaded.verify_consent_chain()["valid"])

    def test_old_file_without_quota_fields_loads_unattributed(self):
        store = self.store
        store.remember("user", "note", "alpha")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            del data["scope_quotas"], data["quota_blocked"]
            for fact in data["facts"]:
                del fact["scope"]
            path.write_text(json.dumps(data), encoding="utf-8")
            loaded = MemoryStore.load(path, clock=lambda: self.now[0])
        self.assertIsNone(loaded.list_facts()[0]["scope"])
        self.assertEqual(loaded.quota_report()["totals"]["blocked_total"], 0)
        loaded.remember("user", "note", "beta")

    def test_malformed_saved_quota_is_rejected_on_load(self):
        store = self.store
        store.set_scope_quota("work", max_facts=1)
        store.remember("user", "note", "alpha", scope="work")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            for change in (
                    lambda d: d.update(scope_quotas="not a list"),
                    lambda d: d["scope_quotas"][0].update(max_facts=-1),
                    lambda d: d["scope_quotas"].append(
                        dict(d["scope_quotas"][0])),
                    lambda d: d.update(quota_blocked=[
                        {"scope": "work", "count": -1}]),
                    lambda d: d["facts"][0].update(scope=7)):
                tampered = copy.deepcopy(data)
                change(tampered)
                path.write_text(json.dumps(tampered), encoding="utf-8")
                with self.assertRaises(MemgateError):
                    MemoryStore.load(path, clock=lambda: self.now[0])

    def test_demo_prints_quota_block_and_report(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(demo(), 0)
        text = out.getvalue()
        self.assertIn("quota write: blocked by scope quota", text)
        self.assertIn('"blocked_total": 1', text)
        self.assertIn('"scope": "work"', text)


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

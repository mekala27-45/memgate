"""Compare the optional removal forecast with actual retention sweeps."""

import json
import tempfile
import unittest
from pathlib import Path

from memgate import MemoryStore, forecast_expiry


class RemovalBucketTests(unittest.TestCase):
    def test_diamond_agrees_with_forecast_and_sweep_without_changing_raw_expiry(self):
        now = 100
        store = MemoryStore(clock=lambda: now)
        root = store.remember("s", "p", "private-root", expires_at=now + 3600)
        left = store.remember("s", "p", "private-left", derived_from=[root.fact_id])
        right = store.remember("s", "p", "private-right", derived_from=[root.fact_id],
                               expires_at=now + 86400)
        store.remember("s", "p", "private-join", derived_from=[left.fact_id, right.fact_id],
                       expires_at=now + 40 * 86400)
        store.remember("s", "p", "private-forever")

        plain = store.export()
        self.assertNotIn("removal_buckets", plain["manifest"])
        self.assertNotIn("removal_buckets", store.export_manifest())
        detailed = store.export(include_removal_buckets=True)
        self.assertEqual(detailed["facts"], plain["facts"])
        manifest = detailed["manifest"]
        self.assertEqual(manifest, store.export_manifest(include_removal_buckets=True))
        self.assertNotIn("private-", json.dumps(manifest))
        effective = manifest.pop("removal_buckets")
        self.assertEqual(manifest, plain["manifest"])
        self.assertEqual(manifest["expiry_buckets"]["visible"]["within_1h"], 1)
        self.assertEqual(effective["visible"]["within_1h"], 4)
        self.assertEqual(effective["visible"]["unbounded"], 1)
        self.assertEqual(sum(effective["visible"].values()), 5)
        forecast = forecast_expiry(detailed["facts"], now=now, horizons_days=[1 / 24])
        self.assertEqual(forecast.within_horizon[1 / 24], 4)
        now += 3600
        self.assertEqual(store.expire_due(), 4)
        self.assertEqual(store.count(), 1)

    def test_earliest_parent_crosses_visibility_boundary_on_reload(self):
        now = 100
        store = MemoryStore(clock=lambda: now)
        early = store.remember("s", "p", "early", expires_at=now + 86400)
        late = store.remember("s", "p", "late", expires_at=now + 7 * 86400)
        join = store.remember("s", "p", "join", derived_from=[late.fact_id, early.fact_id])
        store.remember("s", "p", "leaf", derived_from=[join.fact_id], expires_at=now + 1)
        store.withhold(late.fact_id, scope="work")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            store.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            data["facts"].reverse()
            path.write_text(json.dumps(data), encoding="utf-8")
            store = MemoryStore.load(path, clock=lambda: now)

        doc = store.export("work", include_removal_buckets=True)
        buckets = doc["manifest"]["removal_buckets"]
        self.assertEqual([f["id"] for f in doc["facts"]], [early.fact_id])
        self.assertEqual(buckets["visible"]["within_1d"], 1)
        self.assertEqual(buckets["withheld"]["within_1h"], 1)
        self.assertEqual(buckets["withheld"]["within_1d"], 1)
        self.assertEqual(buckets["withheld"]["within_7d"], 1)
        self.assertEqual(sum(buckets["withheld"].values()), 3)
        now += 86400
        self.assertEqual(store.expire_due(), 3)
        self.assertEqual(store.count(), 1)

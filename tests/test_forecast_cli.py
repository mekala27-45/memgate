import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from memgate.cli import main  # noqa: E402
from memgate.store import MemoryStore  # noqa: E402

DAY = 86_400


class ForecastCommandTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "private-file.json"
        self.now = 1000
        self.store = MemoryStore(clock=lambda: self.now)
        root = self.store.remember(
            "private-subject", "private-key", "private-value",
            scope="private-group", tags=("private-tag",), expires_at=1000 + DAY,
        )
        self.store.remember(
            "trip", "plan", "private-summary", derived_from=(root.fact_id,),
            expires_at=1000 + 30 * DAY,
        )
        self.store.remember("trip", "note", "private-note", expires_at=1000 + 7 * DAY)
        self.store.remember("trip", "city", "private-city")
        hidden = self.store.remember("trip", "other", "private-hidden", expires_at=2000)
        self.store.withhold(hidden.fact_id, scope="private-scope")
        self.doc = self.store.export(scope="private-scope")
        self.doc["facts"].reverse()
        self.source = json.dumps(self.doc)
        self.path.write_bytes(self.source.encode())

    def command(self, *args, code=0, reason=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                actual = main(["forecast", str(self.path), *args])
            except SystemExit as exc:
                actual = exc.code
        self.assertEqual(actual, code)
        self.assertNotIn("private-", out.getvalue() + err.getvalue())
        for fact in self.doc["facts"]:
            self.assertNotIn(fact["id"], out.getvalue() + err.getvalue())
        if code:
            self.assertEqual(out.getvalue(), "")
            self.assertIn("error:", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())
            if reason:
                self.assertIn(reason, err.getvalue())
        else:
            self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_module_uses_export_time_and_preserves_input(self):
        run = subprocess.run(
            [sys.executable, "-m", "memgate", "forecast", str(self.path), "--json"],
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True, text=True, check=True, timeout=10,
        )
        self.assertEqual(run.stderr, "")
        self.assertEqual(json.loads(run.stdout), {
            "now": 1000, "total": 4, "expired": 0, "no_expiry": 1,
            "within_days": {"1": 2, "7": 3, "30": 3},
        })
        self.assertEqual(self.path.read_bytes(), self.source.encode())
        self.assertIn("Within 1 day: 2", self.command())

    def test_advancing_time_counts_only_visible_removals_and_excludes_past_deadlines(self):
        self.now += DAY
        report = json.loads(self.command("--json", "--now", str(self.now)))
        self.assertEqual(report["expired"], 2)
        # One more fact expired in the store, but was withheld from this export.
        self.assertEqual(self.store.expire_due(), 3)
        self.assertEqual(report["total"] - report["expired"],
                         self.store.count(scope="private-scope"))
        self.assertEqual(report["within_days"], {"1": 0, "7": 1, "30": 1})
        self.assertEqual(self.path.read_bytes(), self.source.encode())

    def test_empty_export_is_valid(self):
        empty = MemoryStore(clock=lambda: 0).export()
        self.path.write_text(json.dumps(empty), encoding="utf-8-sig")
        self.assertEqual(json.loads(self.command("--json"))["total"], 0)

    def test_invalid_clocks_and_files_never_echo_content_or_paths(self):
        for time in ("999", "nan", "inf", "private-bad-time", "1e999"):
            with self.subTest(time=time):
                self.command("--now", time, code=2)
        self.command("private-extra-arg", code=2)
        with patch("memgate.forecast_cli.MAX_BYTES", len(self.source) - 1):
            self.command(code=2)
        for bad in (b"\xff", b'{"private-key":', b"[" * 2000,
                    ('{"facts":[],' + self.source[1:]).encode()):
            self.path.write_bytes(bad)
            self.command(code=2)
        self.path.unlink()
        self.command(code=2)

    def test_manifest_only_or_incomplete_exports_are_rejected(self):
        manifest = self.doc["manifest"]
        for invalid in (
            None, [], manifest, self.doc["facts"], {"manifest": manifest},
            {"facts": [], "manifest": manifest},
            {"facts": {}, "manifest": manifest},
            *({"facts": self.doc["facts"], "manifest": {**manifest, **change}}
              for change in ({"manifest_version": True}, {"manifest_version": 2},
                             {"counts": None}, {"counts": {"visible": 4.0}},
                             {"generated_at": False}, {"generated_at": float("nan")})),
        ):
            self.path.write_text(json.dumps(invalid), encoding="utf-8")
            self.command(code=2)

    def test_diagnostics_explain_the_rejected_field_without_printing_values(self):
        self.command("--now", "999", code=2, reason="earlier than the export")
        self.command("--now", "private-invalid", code=2, reason="Unix seconds")
        first = self.doc["facts"][0]
        first["derived_from"] = [first["id"]]
        self.path.write_text(json.dumps(self.doc), encoding="utf-8")
        self.command(code=2, reason="cyclic fact lineage")
        first["derived_from"] = ["private-missing"]
        self.path.write_text(json.dumps(self.doc), encoding="utf-8")
        self.command(code=2, reason="missing a parent")
        self.doc["facts"].pop()
        self.path.write_text(json.dumps(self.doc), encoding="utf-8")
        self.command(code=2, reason="visible count")

    def test_bad_expiry_and_lineage_are_rejected(self):
        first, second, *rest = self.doc["facts"]
        for bad in (
            None, {}, {**first, "id": second["id"]},
            {**first, "derived_from": "private-parent"},
            {**first, "derived_from": ["private-missing"]},
            {**first, "derived_from": [first["id"]]},
            {key: val for key, val in first.items() if key != "expires_at"},
            *({**first, "expires_at": val}
              for val in (True, "private-deadline", float("inf"), 10**500)),
        ):
            doc = {**self.doc, "facts": [bad, second, *rest]}
            self.path.write_text(json.dumps(doc), encoding="utf-8")
            self.command("--json", code=2)

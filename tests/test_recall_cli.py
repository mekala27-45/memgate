"""Exercise the recall report through the installed command interface."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
SAMPLE = (
    b'\n{"scope":"private-team","outcome":"hit","value":"private-cell"}\r\n'
    b'{"scope":"private-team","result":"empty"}\n   \n'
    b'{"scope":"private-team","outcome":"blocked"}\n'
    b'{"scope":"private-team","result":"private-answer"}\n'
    b'{"scope":"private-team","outcome":"private-status"}'
)


class RecallCliTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "private-filename.jsonl"

    def invoke(self, *args, data=b""):
        return subprocess.run(
            [sys.executable, "-m", "memgate", "recall-mix", *args],
            cwd=self.path.parent,
            env={**os.environ, "PYTHONPATH": str(SRC)},
            input=data,
            capture_output=True,
            timeout=15,
        )

    def assert_rejected(self, result):
        self.assertEqual(result.returncode, 2, result.stderr[:300])
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr)
        self.assertNotIn(b"private-", result.stderr.lower())
        self.assertNotIn(b"Traceback", result.stderr)

    def test_default_file_report_and_stdin_json_omit_private_fields(self):
        self.path.write_bytes(SAMPLE)
        human = self.invoke(self.path)
        machine = self.invoke("-", "--json", data=SAMPLE)
        for result in (human, machine):
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(b"private-", (result.stdout + result.stderr).lower())
        self.assertIn(b"Recall mix", human.stdout)
        self.assertIn(b"50.0%", human.stdout)
        report = json.loads(machine.stdout)
        self.assertNotIn("by_scope", report)
        self.assertEqual(report["recalls"], 5)
        self.assertEqual(report["unknown"], 2)
        self.assertEqual(report["hit_rate"], 0.5)
        self.assertIsInstance(report["unknown_outcomes"], list)

    def test_scope_labels_require_explicit_json_opt_in(self):
        self.assert_rejected(self.invoke("-", "--by-scope", data=SAMPLE))
        self.path.write_bytes(SAMPLE)
        result = self.invoke(self.path, "--json", "--by-scope")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        expected = {"hits": 1, "misses": 1, "withheld": 1, "unknown": 2}
        self.assertEqual(report.pop("by_scope"), {"private-team": expected})
        self.assertNotIn("private-", json.dumps(report).lower())
        self.assertEqual({key: report[key] for key in expected}, expected)

    def test_malformed_flags_do_not_echo_values_or_enable_scope_names(self):
        for option in ("--json=private-file", "--by-scope=private-team", "--by-sc"):
            with self.subTest(option=option):
                self.assert_rejected(self.invoke("-", "--json", option, data=SAMPLE))

    def test_empty_input_and_exact_line_limit(self):
        empty = self.invoke("-", "--json", data=b"\r\n  ")
        self.assertEqual(empty.returncode, 0)
        self.assertIsNone(json.loads(empty.stdout)["hit_rate"])
        data = b'{"result":"found"}'.ljust(1024 * 1024) + b"\r\n"
        full = self.invoke("-", "--json", data=data)
        self.assertEqual(full.returncode, 0)
        self.assertEqual(json.loads(full.stdout)["hits"], 1)

    def test_bad_line_after_valid_records_has_no_partial_report(self):
        for row in (
            b'{"private-field":',
            b'{"scope":"private-\xff"}',
            b'["private-item"]',
            b'{"nested":{"private-key":1,"private-key":2}}',
            b'{"private-number":NaN}',
            b'{"private-number":1e999}',
            b'{"scope":{"private-label":1}}',
            b'{"scope":"  "}',
            b'{"scope":"private-\\ud800"}',
            b'{"value":"private-' + b"x" * (1024 * 1024) + b'"}',
        ):
            with self.subTest(row=row[:40]):
                data = b'{"outcome":"hit"}\r\n\n   \n' + row + b"\n"
                result = self.invoke("-", "--json", data=data)
                self.assert_rejected(result)
                self.assertIn(b"line 4", result.stderr.lower())

    def test_unreadable_input_hides_paths(self):
        for path in (self.path, self.path.parent):
            with self.subTest(path=path):
                result = self.invoke(path, "--json")
                self.assert_rejected(result)
                self.assertNotIn(os.fsencode(self.path.parent), result.stderr)

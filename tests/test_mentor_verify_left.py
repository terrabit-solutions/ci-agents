"""Tests of mentor/verify_left.py: what keeps mentor-ok off after the last check.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "mentor" / "verify_left.py"

MODULES = [{"module": "mod_a"}, {"module": "mod_b"}]


def report(module: str, *severities: str) -> dict:
    return {"module": module, "verdict": "ok",
            "findings": [{"severity": s, "text": "x"} for s in severities]}


class TestVerifyLeft(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.modules = self.root / "modules.json"
        self.verify = self.root / "verify.json"
        self.output = self.root / "output"
        self.modules.write_text(json.dumps(MODULES), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, GITHUB_OUTPUT=str(self.output))
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args],
                              capture_output=True, text=True, env=env, check=True)

    def left(self, data=None, raw: str | None = None) -> subprocess.CompletedProcess:
        if raw is not None:
            self.verify.write_text(raw, encoding="utf-8")
        elif data is not None:
            self.verify.write_text(json.dumps(data), encoding="utf-8")
        return self.run_script("left", str(self.modules), str(self.verify))

    def round(self, data) -> str:
        self.verify.write_text(json.dumps(data), encoding="utf-8")
        self.run_script("round", str(self.verify))
        return self.output.read_text(encoding="utf-8")

    def test_clean_report_leaves_nothing(self):
        result = self.left([report("mod_a"), report("mod_b", "minor", "observație")])
        self.assertEqual(result.stdout.strip(), "0")
        self.assertEqual(result.stderr, "")

    def test_serious_findings_are_counted(self):
        result = self.left([report("mod_a", "critic", "minor"), report("mod_b", "major")])
        self.assertEqual(result.stdout.strip(), "2")

    def test_empty_report_leaves_every_module(self):
        result = self.left([])
        self.assertEqual(result.stdout.strip(), "2")
        self.assertIn("mod_a, mod_b", result.stderr)

    def test_module_not_reported_is_left(self):
        result = self.left([report("mod_a")])
        self.assertEqual(result.stdout.strip(), "1")
        self.assertIn("mod_b", result.stderr)
        self.assertNotIn("mod_a", result.stderr)

    def test_entry_without_findings_list_is_no_report(self):
        result = self.left([report("mod_a"), {"module": "mod_b", "verdict": "ok"}, "mod_b", None])
        self.assertEqual(result.stdout.strip(), "1")

    def test_missing_report_is_unknown(self):
        self.assertEqual(self.left().stdout.strip(), "?")

    def test_broken_or_non_list_report_is_unknown(self):
        self.assertEqual(self.left(raw="{not json").stdout.strip(), "?")
        self.assertEqual(self.left({"module": "mod_a", "findings": []}).stdout.strip(), "?")

    def test_round_asks_for_a_fix_on_serious_findings(self):
        self.assertEqual(self.round([report("mod_a", "major")]), "fix=true\n")

    def test_round_does_not_fix_minor_or_unchecked(self):
        self.assertEqual(self.round([report("mod_a", "minor")]), "fix=false\n")

    def test_round_without_report_does_not_fix(self):
        self.run_script("round", str(self.verify))
        self.assertEqual(self.output.read_text(encoding="utf-8"), "fix=false\n")

    def test_usage_error(self):
        result = subprocess.run([sys.executable, "-I", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()

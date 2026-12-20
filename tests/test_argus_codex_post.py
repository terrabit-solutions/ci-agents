"""Tests of argus/codex_post.py: what of Codex's JSON reaches the PR.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "argus"))

import codex_post  # noqa: E402


def finding(**kw) -> dict:
    base = {"path": "m/security/ir.model.access.csv", "line": 4, "severity": "blocking",
            "rule": "record rule missing!", "match": "access_x", "body": "Lipsește regula."}
    base.update(kw)
    return base


class TestValidate(unittest.TestCase):
    def test_keeps_a_good_finding_and_cleans_the_rule(self):
        out = codex_post.validate({"summary": "s", "findings": [finding(path="./a.py")]})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["path"], "a.py")
        self.assertEqual(out[0]["rule"], "record-rule-missing")

    def test_keeps_the_dot_of_a_hidden_directory(self):
        out = codex_post.validate({"summary": "s", "findings": [finding(path=".github/workflows/argus.yml")]})
        self.assertEqual(out[0]["path"], ".github/workflows/argus.yml")

    def test_strips_a_severity_label_from_the_body(self):
        out = codex_post.validate({"summary": "s", "findings": [finding(body="🔴 **blocant** Lipsește regula.")]})
        self.assertEqual(out[0]["body"], "Lipsește regula.")

    def test_drops_the_unusable_ones(self):
        bad = [finding(severity="huge"), finding(line=0), finding(match=" "), finding(body=""),
               {"path": "x"}, "text"]
        self.assertEqual(codex_post.validate({"summary": "s", "findings": bad}), [])

    def test_caps_the_number_of_findings(self):
        many = [finding(line=n + 1) for n in range(30)]
        self.assertEqual(len(codex_post.validate({"summary": "s", "findings": many})), codex_post.MAX_FINDINGS)

    def test_needs_a_summary(self):
        with self.assertRaises(ValueError):
            codex_post.validate({"findings": []})


if __name__ == "__main__":
    unittest.main()

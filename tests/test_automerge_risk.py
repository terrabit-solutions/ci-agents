"""Tests of the risk classifier of a PR (automerge/risk.py).

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "automerge"))
import risk  # noqa: E402


def f(path, add=3, dele=1, patch="+x = 1\n-x = 0", status="modified"):
    return {"filename": path, "additions": add, "deletions": dele, "patch": patch, "status": status}


MANIFEST = f("mod_a/__manifest__.py", 1, 1, '-    "version": "19.0.1.0.1",\n+    "version": "19.0.1.0.2",')
TEST = f("mod_a/tests/test_repro_1.py", 30, 0, "+def test_x(self):\n+    pass", "added")
CODE = f("mod_a/models/m.py", 4, 1, "+    if not x:\n+        raise UserError(self.env._('no'))")
DOCS = [f("mod_a/README.rst"), f("mod_a/readme/HISTORY.md"), f("mod_a/static/description/index.html")]


class TestRisk(unittest.TestCase):
    def check(self, files, expected, fragment=None):
        level, reasons = risk.classify(files)
        self.assertEqual(level, expected, reasons)
        if fragment:
            self.assertTrue(any(fragment in r for r in reasons), reasons)

    def test_small_fix_with_test_is_low(self):
        self.check([MANIFEST, CODE, TEST, *DOCS], "low")

    def test_no_test_is_high(self):
        self.check([MANIFEST, CODE, *DOCS], "high", "niciun test")

    def test_only_test_is_high(self):
        self.check([TEST, *DOCS], "high", "nu schimbă cod")

    def test_two_modules_is_high(self):
        self.check([CODE, TEST, f("mod_b/models/n.py")], "high", "2 module")

    def test_sensitive_module_is_high(self):
        self.check(
            [f("deltatech_account_scenario/models/a.py"), f("deltatech_account_scenario/tests/test_a.py")],
            "high",
            "modul sensibil",
        )

    def test_raw_sql_is_high(self):
        sql = f("mod_a/models/m.py", 3, 0, '+    self.env.cr.execute("select 1")')
        self.check([sql, TEST], "high", "SQL brut")

    def test_sudo_and_new_field_are_high(self):
        self.check([f("mod_a/models/m.py", 1, 0, "+    r = self.sudo().x"), TEST], "high", "sudo")
        self.check([f("mod_a/models/m.py", 1, 0, "+    n = fields.Char()"), TEST], "high", "câmp nou")

    def test_comment_with_risky_word_is_ignored(self):
        comment = f("mod_a/models/m.py", 1, 0, "+    # we do not use cr.execute here")
        self.check([comment, TEST], "low")

    def test_security_and_migration_are_high(self):
        self.check([CODE, TEST, f("mod_a/security/ir.model.access.csv")], "high", "securitate")
        self.check([CODE, TEST, f("mod_a/migrations/19.0.1.0/post.py")], "high", "securitate")

    def test_manifest_with_depends_change_is_high(self):
        manifest = f("mod_a/__manifest__.py", 1, 0, '+    "depends": ["base", "sale"],')
        self.check([manifest, CODE, TEST], "high", "manifestul")

    def test_big_diff_is_high(self):
        big = f("mod_a/models/m.py", 90, 0, "+    y = 1")
        self.check([big, TEST], "high", "linii de cod")

    def test_too_many_code_files_is_high(self):
        files = [f(f"mod_a/models/m{i}.py") for i in range(4)]
        self.check([*files, TEST], "high", "fișiere de cod")

    def test_unreadable_patch_is_high(self):
        self.check([f("mod_a/models/m.py", 5, 5, None), TEST], "high", "nu se poate citi")

    def test_file_outside_modules_is_high(self):
        self.check([CODE, TEST, f(".github/workflows/x.yml")], "high", "în afara modulelor")


if __name__ == "__main__":
    unittest.main()

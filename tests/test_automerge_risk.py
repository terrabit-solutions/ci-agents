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
        self.check([f("mod_a/models/m.py", 1, 0, "+    r = self.sudo().x"), TEST], "high", "drepturi")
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


class TestRiskGaps(unittest.TestCase):
    """Diffs that looked harmless to the first version and must now be high."""

    check = TestRisk.check

    def code(self, line, path="mod_a/models/m.py"):
        return f(path, 1, 0, "@@ -1 +1 @@\n" + line)

    def test_removed_guard_is_high(self):
        removed = f("mod_a/models/m.py", 0, 1, "@@ -1 +0 @@\n-    if not self.env.user.has_group('base.group_system'):")
        self.check([removed, TEST], "high", "verificare")
        self.check([f("mod_a/models/m.py", 0, 1, "@@ -1 +0 @@\n-        raise UserError('x')"), TEST], "high", "verificare")

    def test_non_python_code_is_high(self):
        for path in ("mod_a/data/rules.xml", "mod_a/views/v.xml", "mod_a/static/src/js/a.js", "mod_a/data/x.csv", "mod_a/hooks.py"):
            self.check([self.code("+<record model='ir.rule'/>", path), TEST], "high", "allowlist")

    def test_renamed_into_docs_is_high(self):
        moved = dict(f("mod_a/i18n/ir.model.access.csv", 0, 0, None, "renamed"), previous_filename="mod_a/security/ir.model.access.csv")
        self.check([moved, CODE, TEST], "high", "redenumit")

    def test_removed_code_file_is_high(self):
        self.check([f("mod_a/models/m.py", 0, 5, "@@\n-x = 1", "removed"), CODE, TEST], "high", "șters")

    def test_privilege_and_sql_variants_are_high(self):
        for line in ("+    self.env.cr.executemany('x', [])", "+    rec.with_user(1).write({})", "+    r = self.env.su",
                     "+    uid = SUPERUSER_ID", "+    self.env['account.move'].search([]).write({})",
                     "+    self.search([]).unlink()", "+    requests.post(url)"):
            self.check([self.code(line), TEST], "high")

    def test_more_sensitive_modules_are_high(self):
        for module in ("bitshop_delivery_cod", "deltatech_stock_x", "sale_x", "e_transport", "l10n_md_x", "deltatech_pos",
                       "deltatech_edi", "bitshop_revolut", "deltatech_price"):
            code = f(module + "/models/m.py", 1, 0, "+    x = 1")
            self.check([code, f(module + "/tests/test_a.py", 1, 0, "+def test_x(self): pass")], "high", "sensibil")

    def test_names_that_only_look_sensitive_stay_low(self):
        code = f("bitshop_delivery/models/m.py", 1, 0, "+    x = 1")
        self.check([code, f("bitshop_delivery/tests/test_a.py", 1, 0, "+def test_x(self): pass")], "low")

    def test_doc_paths_only_at_module_level(self):
        self.check([self.code("+    r = self.sudo()", "mod_a/models/i18n/evil.py"), TEST], "high", "drepturi")


class TestRiskControllersAndTests(unittest.TestCase):
    """A public route and a weakened test must never be rated low."""

    check = TestRisk.check

    def test_controller_is_high(self):
        for line in ('+    @http.route("/x", type="json", auth="public")', '+    @http.route("/x", auth="none", csrf=False)',
                     "+    x = 1"):
            code = f("mod_a/controllers/main.py", 1, 0, "@@ -1 +1 @@\n" + line)
            self.check([code, TEST], "high", "allowlist")

    def test_assertion_removed_from_existing_test_is_high(self):
        weakened = f("mod_a/tests/test_a.py", 0, 1, "@@ -5,1 +5,0 @@\n-        self.assertEqual(x, 1)")
        self.check([CODE, weakened, TEST], "high", "linii șterse")

    def test_assertion_changed_in_existing_test_is_high(self):
        changed = f("mod_a/tests/test_a.py", 1, 1, "@@ -5 +5 @@\n-        self.assertEqual(x, 1)\n+        self.assertEqual(x, 2)")
        self.check([CODE, changed], "high", "linii șterse")

    def test_deleted_line_in_test_helper_is_high(self):
        helper = f("mod_a/tests/common.py", 0, 1, "@@ -3 +3,0 @@\n-        cls.company.country_id = cls.ro")
        self.check([CODE, helper, TEST], "high", "linii șterse")

    def test_removed_or_renamed_test_is_high(self):
        self.check([CODE, TEST, f("mod_a/tests/test_old.py", 0, 20, "@@\n-x = 1", "removed")], "high", "test șters")
        moved = dict(f("mod_a/tests/test_b.py", 0, 0, None, "renamed"), previous_filename="mod_a/tests/test_a.py")
        self.check([CODE, TEST, moved], "high", "redenumit")

    def test_unreadable_test_patch_is_high(self):
        self.check([CODE, f("mod_a/tests/test_a.py", 900, 0, None, "added")], "high", "nu se poate citi")

    def test_added_skip_is_high(self):
        for line in ("+    @unittest.skip('later')", "+        self.skipTest('x')", "+    @expectedFailure", "+        return"):
            skipped = f("mod_a/tests/test_a.py", 1, 0, "@@ -4 +4,1 @@\n" + line)
            self.check([CODE, skipped], "high", "dezactivat")

    def test_new_test_file_is_low(self):
        init = f("mod_a/tests/__init__.py", 1, 0, "@@ -1 +1,2 @@\n+from . import test_repro_1")
        self.check([MANIFEST, CODE, init, TEST, *DOCS], "low")

    def test_extended_existing_test_is_low(self):
        extended = f("mod_a/tests/test_a.py", 3, 0, "@@ -9 +9,3 @@\n+    def test_y(self):\n+        self.assertTrue(1)\n+        return_value = 1")
        self.check([CODE, extended], "low")

    def test_only_test_init_touched_is_high(self):
        init = f("mod_a/tests/__init__.py", 1, 0, "@@ -1 +1,2 @@\n+from . import test_a")
        self.check([CODE, init], "high", "niciun test")

    def test_wizard_and_report_stay_low(self):
        for path in ("mod_a/wizard/w.py", "mod_a/report/r.py"):
            self.check([f(path, 1, 0, "@@ -1 +1 @@\n+    x = 1"), TEST], "low")


if __name__ == "__main__":
    unittest.main()
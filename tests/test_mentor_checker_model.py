"""Tests of mentor/checker_model.py: Opus for accounting modules, Sonnet for the rest.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "mentor" / "checker_model.py"
sys.path.insert(0, str(ROOT / "mentor"))

import checker_model  # noqa: E402


class TestCheckerModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def module(self, name: str, depends: list[str] | None = None, raw: str | None = None):
        path = self.root / name
        path.mkdir()
        text = raw if raw is not None else repr({"name": name, "version": "20.0.1.0.0", "depends": depends or []})
        (path / "__manifest__.py").write_text(text, encoding="utf-8")

    def choose(self, modules, repo="", override="auto"):
        return checker_model.choose(modules, self.root, repo, override)[0]

    def test_ui_module_is_light(self):
        self.module("deltatech_widget_badge", ["web", "product"])
        self.assertEqual(self.choose(["deltatech_widget_badge"]), "sonnet")

    def test_depends_on_account(self):
        self.module("deltatech_invoice_x", ["account"])
        self.assertEqual(self.choose(["deltatech_invoice_x"]), "opus")

    def test_depends_on_stock_account_or_l10n(self):
        self.module("deltatech_val", ["stock_account"])
        self.module("deltatech_ro", ["l10n_ro"])
        self.assertEqual(self.choose(["deltatech_val"]), "opus")
        self.assertEqual(self.choose(["deltatech_ro"]), "opus")

    def test_name_is_enough(self):
        self.assertEqual(self.choose(["l10n_ro_whatever"]), "opus")
        self.assertEqual(self.choose(["deltatech_account_followup"]), "opus")

    def test_one_accounting_module_wins(self):
        self.module("deltatech_widget_badge", ["web"])
        self.module("deltatech_invoice_x", ["sale", "account_payment"])
        self.assertEqual(self.choose(["deltatech_widget_badge", "deltatech_invoice_x"]), "opus")

    def test_accounting_suite(self):
        self.module("tb_anything", ["base"])
        self.assertEqual(self.choose(["tb_anything"], repo="l10n_ro_ent"), "opus")
        self.assertEqual(self.choose(["tb_anything"], repo="l10n-romania-oca"), "opus")
        self.assertEqual(self.choose(["tb_anything"], repo="bitshop"), "sonnet")

    def test_unreadable_manifest_is_strong(self):
        self.module("deltatech_broken", raw="{ not python")
        self.assertEqual(self.choose(["deltatech_broken"]), "opus")
        self.assertEqual(self.choose(["deltatech_missing"]), "opus")

    def test_override(self):
        self.module("deltatech_invoice_x", ["account"])
        self.assertEqual(self.choose(["deltatech_invoice_x"], override="sonnet"), "sonnet")
        self.module("deltatech_widget_badge", ["web"])
        self.assertEqual(self.choose(["deltatech_widget_badge"], override="opus"), "opus")

    def test_cli_reads_modules_json(self):
        self.module("deltatech_widget_badge", ["web"])
        (self.root / ".mentor-modules.json").write_text(
            json.dumps([{"module": "deltatech_widget_badge", "action": "create", "reason": "x"}]), encoding="utf-8"
        )
        out = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), ".mentor-modules.json", "--repo", "deltatech"],
            cwd=self.root, capture_output=True, text=True, check=True,
        )
        self.assertEqual(out.stdout.strip(), "model=sonnet")

    def test_cli_bad_json_is_strong(self):
        out = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "missing.json"],
            cwd=self.root, capture_output=True, text=True, check=True,
        )
        self.assertEqual(out.stdout.strip(), "model=opus")


if __name__ == "__main__":
    unittest.main()

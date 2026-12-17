"""Tests of Hefaistos's technical failures: no verdict when Claude's step left nothing.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TEST_FILE = "mod/tests/test_repro_7.py"


def load(name, env):
    spec = importlib.util.spec_from_file_location(f"hefaistos_{name}", ROOT / "hefaistos" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, env):
        spec.loader.exec_module(module)
    return module


class TestCheckResult(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        (self.repo / ".hefaistos").mkdir()

    def check(self, outcome, log="/dev/null"):
        """result.json as check_result.py writes it, or None."""
        subprocess.run(
            [sys.executable, "-I", str(ROOT / "hefaistos" / "check_result.py"), "mod", "7", log, ".hefaistos/out"],
            cwd=self.repo, check=True, capture_output=True, env={**os.environ, "CLAUDE_OUTCOME": outcome},
        )
        path = self.repo / ".hefaistos" / "out" / "result.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_failed_step_with_nothing_left_has_no_verdict(self):
        self.assertIsNone(self.check("failure"))

    def test_failed_step_with_a_report_keeps_the_verdict(self):
        (self.repo / ".hefaistos" / "report.json").write_text('{"verdict": "not_reproduced"}')
        self.assertEqual(self.check("failure")["verdict"], "not_reproduced")

    def test_failed_step_with_a_test_keeps_the_verdict(self):
        (self.repo / TEST_FILE).parent.mkdir(parents=True)
        (self.repo / TEST_FILE).write_text("")
        self.assertEqual(self.check("failure")["verdict"], "not_reproduced")

    def test_reproduced_but_pre_commit_fails_is_not_published(self):
        (self.repo / TEST_FILE).parent.mkdir(parents=True)
        (self.repo / TEST_FILE).write_text("")
        (self.repo / ".hefaistos" / "report.json").write_text('{"verdict": "reproduced"}')
        (self.repo / ".hefaistos" / "checks.log").write_text("ruff....Passed\nexcept-pass at line 54\n")
        (self.repo / "log").write_text("FAIL: TestRepro7.test_x\n")
        (self.repo / ".git" / "info" / "exclude").write_text("log\n")
        for status, verdict, checks in (("1", "unchecked", "except-pass at line 54"), ("0", "reproduced", "")):
            with mock.patch.dict(os.environ, {"CHECKS_STATUS": status}):
                result = self.check("success", "log")
            self.assertEqual((result["verdict"], result["checks"]), (verdict, checks))

    def test_finished_step_without_a_report_keeps_the_verdict(self):
        self.assertEqual(self.check("success")["verdict"], "not_reproduced")


class TestPublish(unittest.TestCase):
    def test_comment_carries_the_marker_zeus_reads(self):
        publish = load("publish", {
            "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "x", "NUMBER": "7", "VERSION": "19.0", "RUN_URL": "http://run",
        })
        spec = importlib.util.spec_from_file_location("zeus_queue", ROOT / "zeus" / "queue.py")
        queue = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(queue)
        with tempfile.TemporaryDirectory() as empty, mock.patch.object(publish, "api") as api, \
                mock.patch.object(sys, "argv", ["publish.py", empty]):
            publish.main()
        body = api.call_args.args[2]["body"]
        self.assertIn("technical failure", body)
        self.assertFalse(queue.was_tried([body]))
        self.assertTrue(queue.was_tried([body, body]))


if __name__ == "__main__":
    unittest.main()

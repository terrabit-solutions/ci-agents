"""Tests of hefaistos/publish.py: which paths it publishes and when it rewrites the branch.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
ENV = {"GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "x", "NUMBER": "7", "VERSION": "19.0", "RUN_URL": "http://run"}
TEST = "mod/tests/test_repro_7.py"
REPRO = {"parents": [{}], "commit": {"message": "[REPRO] mod: x"}}
MERGE = {"parents": [{}, {}], "commit": {"message": "Merge branch '19.0' into 19.0-repro-7"}}
FIX = {"parents": [{}], "commit": {"message": "[FIX] mod: x"}}


def load():
    spec = importlib.util.spec_from_file_location("hefaistos_publish_guards", ROOT / "hefaistos" / "publish.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, ENV):
        spec.loader.exec_module(module)
    return module


class TestPublish(unittest.TestCase):
    def publish(self, result, branch=None, pulls=(), write=True):
        """Runs main(); `branch` is the list of commits the repro branch is ahead by, None when
        there is no branch."""
        module = load()
        calls = []

        def api(method, path, payload=None, allow=()):
            calls.append((method, path, payload))
            if method == "GET" and "/git/ref/heads/19.0-repro-7" in path:
                return None if branch is None else {"object": {"sha": "old"}}
            if method == "GET" and "/compare/" in path:
                return {"ahead_by": len(branch), "commits": branch}
            if method == "GET" and "/pulls?" in path:
                return list(pulls)
            return {"object": {"sha": "base"}, "tree": {"sha": "t"}, "sha": "new", "number": 9, "html_url": "http://pr"}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(module, "api", api), \
                mock.patch.object(module, "create_tree", return_value="t"), \
                mock.patch.object(sys, "argv", ["publish.py", tmp]):
            if write and isinstance(result["files"], list):
                for path in result["files"]:
                    target = Path(tmp) / "files" / path
                    if isinstance(path, str) and not os.path.isabs(path) and ".." not in path:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text("x")
            (Path(tmp) / "result.json").write_text(json.dumps(result))
            module.main()
        return calls

    def result(self, **values):
        return {"module": "mod", "verdict": "reproduced", "files": [TEST], "outcome": "failed", "detail": "1 failed",
                "report": {"summary": "It breaks"}, **values}

    def comments(self, calls):
        return [d["body"] for m, p, d in calls if m == "POST" and p.endswith("/issues/7/comments")]

    def writes(self, calls):
        return [(m, p) for m, p, _d in calls if m != "GET" and "/git/" in p]

    def test_path_problem(self):
        module = load()
        self.assertIsNone(module.path_problem(TEST, "mod"))
        self.assertIsNone(module.path_problem("mod/tests/__init__.py", "mod"))
        for path in ("/etc/passwd", "mod/tests/../../x.py", "mod/models/sale.py", "other/tests/test_x.py",
                     "mod/tests/data.xml", "mod/tests/a b.py", ".github/workflows/x.py", None, 3):
            self.assertIsNotNone(module.path_problem(path, "mod"), path)
        self.assertIsNotNone(module.path_problem("../tests/x.py", ".."))
        self.assertIsNotNone(module.path_problem("a/b/tests/x.py", "a/b"))

    def test_new_branch_is_created(self):
        calls = self.publish(self.result())
        self.assertIn(("POST", "repos/o/r/git/refs"), self.writes(calls))
        self.assertIn("Reproduced: http://pr", self.comments(calls)[0])

    def test_path_outside_the_tests_is_not_published(self):
        for path in ("/etc/hostname", "mod/models/sale.py", "mod/tests/../../.github/workflows/x.py"):
            for verdict in ("reproduced", "not_reproduced", "odoo_bug", "unchecked"):
                with self.subTest(path=path, verdict=verdict), self.assertRaises(SystemExit) as stop:
                    self.publish(self.result(files=[TEST, path], verdict=verdict))
                self.assertIn("refusing to publish", str(stop.exception))

    def test_refusal_writes_nothing(self):
        module = load()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(module, "api") as api, \
                mock.patch.object(sys, "argv", ["publish.py", tmp]):
            (Path(tmp) / "result.json").write_text(json.dumps(self.result(files=["/etc/hostname"])))
            with self.assertRaises(SystemExit):
                module.main()
        api.assert_not_called()

    def test_files_must_be_a_list_of_plain_files(self):
        with self.assertRaises(SystemExit):
            self.publish(self.result(files=TEST))
        with self.assertRaises(SystemExit):
            self.publish(self.result(), write=False)

    def test_link_in_the_result_is_not_published(self):
        module = load()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "files" / TEST
            target.parent.mkdir(parents=True)
            target.symlink_to("/etc/hostname")
            with self.assertRaises(SystemExit):
                module.checked_files(tmp, self.result())

    def test_reproduction_without_a_test_is_not_published(self):
        with self.assertRaises(SystemExit):
            self.publish(self.result(files=[]))

    def test_branch_with_only_the_reproduction_is_reset(self):
        for commits in ([REPRO], [REPRO, MERGE], []):
            with self.subTest(commits=commits):
                calls = self.publish(self.result(), branch=commits)
                patch = [d for m, p, d in calls if m == "PATCH" and p == "repos/o/r/git/refs/heads/19.0-repro-7"]
                self.assertEqual(patch, [{"sha": "new", "force": True}])

    def test_branch_with_a_fix_is_left_alone(self):
        calls = self.publish(self.result(), branch=[REPRO, FIX], pulls=[{"number": 8, "html_url": "http://pr/8"}])
        self.assertEqual(self.writes(calls), [])
        self.assertFalse([1 for m, p, _d in calls if m in ("PATCH", "POST") and "/pulls" in p])
        self.assertIn("left as it is: http://pr/8", self.comments(calls)[0])
        self.assertIn("test_repro_7.py", self.comments(calls)[0])

    def test_branch_with_more_commits_than_listed_is_left_alone(self):
        module = load()
        with mock.patch.object(module, "api", return_value={"ahead_by": 300, "commits": [REPRO] * 250}):
            self.assertFalse(module.only_reproduction("19.0-repro-7"))


if __name__ == "__main__":
    unittest.main()

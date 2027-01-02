"""Tests of Hefaistos's repair: the gate, the verdict and what is published.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "hefaistos"
PASSED = "odoo.tests.result: 0 failed, 0 error(s) of 3 tests when loading database 'odoo'\n"
FAILED = "FAIL: TestRepro7.test_x\nodoo.tests.result: 1 failed, 0 error(s) of 1 tests when loading database 'odoo'\n"
BROKEN = "ERROR: TestOther.test_y\nodoo.tests.result: 0 failed, 1 error(s) of 3 tests when loading database 'odoo'\n"
ENV = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "x", "GH_TOKEN": "x", "NUMBER": "7", "VERSION": "19.0",
       "RUN_URL": "http://run", "PR": "8", "HEAD": "abc"}


def load(name):
    spec = importlib.util.spec_from_file_location(f"hefaistos_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, ENV):
        spec.loader.exec_module(module)
    return module


class TestVerdict(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.write("mod/__manifest__.py", '{"name": "M", "version": "19.0.1.0.9", "depends": ["sale"]}')
        self.write("mod/readme/HISTORY.md", "## 19.0.1.0.9 (2026-12-01)\n\n- Old\n")
        self.write("mod/models/sale.py", "x = 1\n")
        self.write("mod/tests/test_repro_7.py", "pass\n")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "base"]):
            subprocess.run([*git, *args], cwd=self.repo, check=True)
        self.write(".hefaistos/baseline", "")

    def write(self, path, text):
        (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / path).write_text(text)

    def fix(self, verdict="fixed"):
        self.write("mod/models/sale.py", "x = 2\n")
        self.write("mod/models/new.py", "y = 1\n")
        self.write("mod/__manifest__.py", '{"name": "M", "version": "19.0.1.0.10", "depends": ["sale"]}')
        self.write("mod/readme/HISTORY.md", "## 19.0.1.0.10 (2026-12-16)\n\n- [FIX] New\n\n## 19.0.1.0.9\n")
        self.write(".hefaistos/repair.json", json.dumps({"verdict": verdict, "summary": "s"}))

    def check(self, repro=PASSED, module=PASSED, status="0", outcome="success"):
        shutil.rmtree(self.repo / ".hefaistos/out", ignore_errors=True)  # as the workflow does
        self.write(".hefaistos/repro.log", repro)
        self.write(".hefaistos/all.log", module)
        subprocess.run(
            [sys.executable, "-I", str(SCRIPTS / "check_repair.py"), "mod", "7", ".hefaistos/repro.log",
             "1" if repro == FAILED else "0", ".hefaistos/all.log", status, ".hefaistos/out"],
            cwd=self.repo, check=True, capture_output=True, env={**os.environ, "CLAUDE_OUTCOME": outcome},
        )
        path = self.repo / ".hefaistos/out/result.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_fixed(self):
        self.fix()
        result = self.check()
        self.assertEqual((result["verdict"], result["problems"]), ("fixed", []))
        self.assertIn("mod/models/new.py", result["files"])
        self.assertIn("+y = 1", result["diff"])
        self.assertTrue((self.repo / ".hefaistos/out/files/mod/models/sale.py").exists())

    def assertRefused(self, result, text):
        self.assertEqual(result["verdict"], "not_fixed")
        self.assertIn(text, " ".join(result["problems"]))
        self.assertFalse((self.repo / ".hefaistos/out/files/mod").exists())

    def test_failing_tests_refuse_it(self):
        self.fix()
        self.assertRefused(self.check(repro=FAILED), "reproduction test")
        self.assertRefused(self.check(module=BROKEN, status="1"), "TestOther.test_y")
        self.assertRefused(self.check(module="", status="124"), "time limit")
        self.assertRefused(self.check(module=""), "no test ran")

    def test_what_failed_before_is_not_held_against_it(self):
        self.fix()
        self.write(".hefaistos/before.log", BROKEN + FAILED)
        names = subprocess.run(
            [sys.executable, "-I", str(SCRIPTS / "check_repair.py"), "--failing", "7", ".hefaistos/before.log"],
            cwd=self.repo, check=True, capture_output=True, text=True).stdout
        self.assertEqual(names, "TestOther.test_y\n")
        self.write(".hefaistos/before.txt", names)
        with mock.patch.dict(os.environ, {"FAILED_BEFORE": ".hefaistos/before.txt"}):
            result = self.check(module=BROKEN, status="1")
            self.assertEqual((result["verdict"], result["problems"]), ("fixed", []))
            self.assertIn("failed before the repair too: TestOther.test_y", result["module_tests"])
            new = BROKEN.replace("test_y", "test_z")
            self.assertRefused(self.check(module=BROKEN + new, status="1"), "failed: TestOther.test_z; failed before")
            self.assertRefused(self.check(module=BROKEN, status="124"), "time limit")

    def test_set_up_class_is_told_by_its_class(self):
        repair = load("check_repair")
        self.assertEqual(repair.failing("ERROR: setUpClass (odoo.addons.m.tests.test_a.TestA)\nFAIL: TestB.test_b\n"),
                         {"setUpClass (odoo.addons.m.tests.test_a.TestA)", "TestB.test_b"})

    def test_only_generated_pages_are_published(self):
        self.fix()
        page = "mod/static/description/index.html"
        self.write(page, "<p>page</p>")
        self.assertRefused(self.check(), "generated")
        self.write(".hefaistos/generated", f"{page}\n")
        result = self.check()
        self.assertEqual((result["verdict"], result["generated"]), ("fixed", [page]))
        self.assertIn(page, result["files"])
        self.assertNotIn("<p>page</p>", result["diff"])
        # The list opens only the two pages, nothing else.
        self.write("mod/security/x.xml", "x")
        self.write(".hefaistos/generated", f"{page}\nmod/security/x.xml\n")
        self.assertRefused(self.check(), "security")

    def test_changed_test_refuses_it(self):
        self.fix()
        self.write("mod/tests/test_repro_7.py", "assert True\n")
        self.assertRefused(self.check(), "the tests are the proof")

    def test_outside_security_and_deleted_refuse_it(self):
        self.fix()
        self.write("other/x.py", "")
        self.assertRefused(self.check(), "outside mod/")
        (self.repo / "other/x.py").unlink()
        self.write("mod/security/ir.model.access.csv", "id\n")
        self.assertRefused(self.check(), "access rights")
        (self.repo / "mod/security/ir.model.access.csv").unlink()
        (self.repo / "mod/models/sale.py").unlink()
        self.assertRefused(self.check(), "deleted")

    def test_manifest_and_history(self):
        self.fix()
        self.write("mod/__manifest__.py", '{"name": "M", "version": "19.0.1.0.10", "depends": ["sale", "stock"]}')
        self.assertRefused(self.check(), "more than its version")
        self.write("mod/__manifest__.py", '{"name": "M", "version": "19.0.1.0.9", "depends": ["sale"]}')
        self.assertRefused(self.check(), "not raised")
        self.write("mod/__manifest__.py", '{"name": "M", "version": "19.0.1.0.11", "depends": ["sale"]}')
        self.assertRefused(self.check(), "no entry for 19.0.1.0.11")

    def test_refusal_of_claude_is_kept(self):
        self.write(".hefaistos/repair.json", '{"verdict": "needs_decision"}')
        self.assertEqual(self.check(repro=FAILED)["verdict"], "needs_decision")

    def test_technical_failure_has_no_verdict(self):
        self.assertIsNone(self.check(repro=FAILED, outcome="failure"))

    def test_before(self):
        for log, last, verdict in ((FAILED, "go", None), (PASSED, "stop", "already_fixed"), ("", "stop", "not_started")):
            self.write(".hefaistos/b.log", log)
            out = subprocess.run(
                [sys.executable, "-I", str(SCRIPTS / "check_repair.py"), "--before", "mod", "7", ".hefaistos/b.log", "b"],
                cwd=self.repo, check=True, capture_output=True, text=True).stdout
            self.assertEqual(out.splitlines()[-1], last)
            if verdict:
                self.assertEqual(json.loads((self.repo / "b/result.json").read_text())["verdict"], verdict)


class TestPublish(unittest.TestCase):
    def publish(self, result, head="abc"):
        module = load("publish_repair")
        calls = []

        def api(method, path, payload=None, allow=()):
            calls.append((method, path, payload))
            return {"object": {"sha": head}, "tree": {"sha": "t"}, "sha": "new"}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(module, "api", api), \
                mock.patch.object(module, "create_tree", return_value="t"), \
                mock.patch.object(module, "add_labels") as labels, \
                mock.patch.object(sys, "argv", ["publish_repair.py", tmp]):
            if result:
                for path in result["files"]:
                    target = Path(tmp) / "files" / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("x")
                (Path(tmp) / "result.json").write_text(json.dumps(result))
            module.main()
        return calls, labels

    def result(self, **values):
        return {"module": "mod", "verdict": "fixed", "files": ["mod/models/sale.py"], "repro": "passed",
                "module_tests": "3 test(s) passed", "diff": "+x", "report": {"summary": "Clear it", "accounting": True}, **values}

    def test_fixed_is_one_commit_not_forced(self):
        calls, labels = self.publish(self.result())
        patches = [(p, d) for m, p, d in calls if m == "PATCH"]
        self.assertEqual(patches[0], ("repos/o/r/git/refs/heads/19.0-repro-7", {"sha": "new", "force": False}))
        self.assertEqual(patches[1][1]["title"], "[19.0][FIX] mod: Clear it")
        self.assertIn("Fixes #7", patches[1][1]["body"])
        self.assertNotIn("draft", patches[1][1])
        labels.assert_called_once_with(8, ["needs-pacioli"])

    def test_fix_without_accounting_gets_no_label(self):
        _calls, labels = self.publish(self.result(report={"summary": "Clear it"}))
        labels.assert_not_called()

    def test_partial_fix_does_not_close_the_issue(self):
        report = {"summary": "[FIX] mod: Clear it", "remaining": "the import"}
        calls, _labels = self.publish(self.result(report=report))
        pr = [d for m, p, d in calls if m == "PATCH"][1]
        self.assertEqual(pr["title"], "[19.0][FIX] mod: Clear it")
        self.assertNotIn("Fixes #7", pr["body"])
        self.assertIn("Refs #7", pr["body"])
        self.assertIn("the import", pr["body"])

    def test_blocked_fix_says_what_it_changed(self):
        calls, _labels = self.publish(self.result(
            verdict="not_fixed", claimed="fixed", problems=["p"], report={"change": "cleared", "risk": "look"}))
        self.assertIn("cleared", calls[1][2]["body"])
        self.assertIn("look", calls[1][2]["body"])

    def test_moved_branch_gets_only_a_comment(self):
        calls, _labels = self.publish(self.result(), head="other")
        self.assertFalse([c for c in calls if c[0] == "PATCH"])
        self.assertIn("branch changed meanwhile", calls[-1][2]["body"])

    def test_paths_are_checked_again(self):
        for path in (".github/workflows/x.yml", "mod/tests/test_repro_7.py", "mod/../x.py"):
            with self.assertRaises(SystemExit):
                self.publish(self.result(files=[path]))

    def test_others_comment_on_the_pr_and_take_the_label_off(self):
        for result in (None, self.result(verdict="needs_decision", files=[]), self.result(verdict="not_fixed", problems=["p"]),
                       self.result(verdict="already_fixed", files=[]), self.result(verdict="not_started", files=[])):
            calls, _labels = self.publish(result)
            self.assertEqual([c[0] for c in calls], ["DELETE", "POST"])
            self.assertEqual(calls[1][1], "repos/o/r/issues/8/comments")


class TestCreateTree(unittest.TestCase):
    def test_a_blob_not_seen_yet_is_asked_again(self):
        publish = load("publish")
        with mock.patch.object(publish, "api", side_effect=[None, None, {"sha": "t"}]) as api, \
                mock.patch.object(publish.time, "sleep"):
            self.assertEqual(publish.create_tree("b", []), "t")
        self.assertEqual(api.call_count, 3)


class TestGate(unittest.TestCase):
    def run_gate(self, event, files=("mod/tests/test_repro_7.py", "mod/tests/__init__.py"), others=(),
                 permission="write", merge=201, author="hefaistos-terrabit[bot]", labels=()):
        gate = load("gate")
        outputs = {}
        pr = {"number": 8, "state": "open", "user": {"login": author}, "labels": [{"name": n} for n in labels], "base": {"ref": "19.0"},
              "head": {"ref": "19.0-repro-7", "repo": {"full_name": "o/r"}}}

        def api(path, allow_404=False):
            if "/permission" in path:
                return {"permission": permission}
            if "/files" in path:
                return [{"filename": f} for f in files]
            if "/timeline" in path:
                return [{"event": "cross-referenced", "source": {"issue": {
                    "number": n, "state": "open", "pull_request": {"url": "u"}, "repository": {"full_name": "o/r"}}}}
                    for n in (8, *others)]
            if "/git/ref/" in path:
                return {"object": {"sha": "head"}}
            return pr if re.search(r"/pulls/8$", path) else {"state": "open"}

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "event.json"
            path.write_text(json.dumps({"sender": {"login": "ana"}, **event}))
            with mock.patch.object(gate, "api", api), mock.patch.object(gate, "merge_base", return_value=merge) as merged, \
                    mock.patch.object(gate, "output", lambda **v: outputs.update(v)), \
                    mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(path), "RUNNER_TEMP": tmp, "GITHUB_RUN_ID": "77"}):
                try:
                    gate.main()
                except SystemExit:
                    pass
            if "notice" in outputs:
                outputs["text"] = Path(outputs["notice"]).read_text()
        return outputs, merged

    LABEL = {"action": "labeled", "label": {"name": "repara"}, "pull_request": {"number": 8}}

    def test_label_starts_it(self):
        outputs, _merged = self.run_gate(self.LABEL)
        self.assertEqual(outputs, {"mode": "repair", "pr": 8, "number": 7, "run": "true", "module": "mod",
                                   "version": "19.0", "head": "head", "manual": "true"})

    def test_refusals_do_not_touch_the_branch(self):
        for kwargs in ({"files": ("mod/tests/test_repro_7.py", "mod/models/sale.py")}, {"others": (9,)},
                       {"permission": "read"}, {"author": "ana"}):
            outputs, merged = self.run_gate(self.LABEL, **kwargs)
            self.assertEqual(outputs["run"], "false", kwargs)
            merged.assert_not_called()
        self.assertEqual(self.run_gate({**self.LABEL, "label": {"name": "wip"}})[0]["run"], "false")

    def test_dispatch_goes_ahead_with_other_prs(self):
        self.assertEqual(self.run_gate({"inputs": {"pr": "8"}}, others=(9,))[0]["run"], "true")

    def test_zeus_may_start_it_but_not_before_pacioli(self):
        zeus = {"inputs": {"pr": "8"}, "sender": {"login": "github-actions[bot]"}}
        with mock.patch.dict(os.environ, {"TRUSTED_DISPATCHERS": "github-actions[bot]"}):
            self.assertEqual(self.run_gate(zeus, permission="none")[0]["run"], "true")
            self.assertEqual(self.run_gate(zeus, labels=("needs-pacioli",))[0]["run"], "false")
            # the label event is a person's
            self.assertEqual(self.run_gate({**self.LABEL, "sender": zeus["sender"]}, permission="none")[0]["run"], "false")

    def test_conflict_and_refused_merge_stop_it(self):
        for status in (409, 403):
            outputs, _merged = self.run_gate(self.LABEL, merge=status)
            self.assertEqual(outputs["run"], "false")
            self.assertIn("notice", outputs)
            self.assertIn("/o/r/actions/runs/77", outputs["text"])


if __name__ == "__main__":
    unittest.main()

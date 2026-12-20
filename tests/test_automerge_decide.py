"""Tests of the decision to merge a PR on its risk alone (automerge/decide.py, AUTO_RISK_LOW).

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "automerge"))
import decide  # noqa: E402

HEAD = "h" * 40
LOW = [
    {"filename": "mod_a/__manifest__.py", "additions": 1, "deletions": 1, "status": "modified",
     "patch": '-    "version": "19.0.1.0.1",\n+    "version": "19.0.1.0.2",'},
    {"filename": "mod_a/models/m.py", "additions": 2, "deletions": 0, "status": "modified",
     "patch": "+    if not x:\n+        raise UserError(self.env._('no'))"},
    {"filename": "mod_a/tests/test_repro_1.py", "additions": 9, "deletions": 0, "status": "added",
     "patch": "+def test_x(self):\n+    pass"},
]
HIGH = [dict(LOW[1], patch="+    self.env.cr.execute('x')")] + LOW[2:]


def make_pr(labels=("argus-ok", "mentor-ok", "wip"), draft=True, user=decide.HEFAISTOS, title="[19.0][FIX] m: x", base="19.0"):
    return {"number": 7, "node_id": "PR_1", "state": "open", "draft": draft, "title": title,
            "user": {"login": user}, "labels": [{"name": n} for n in labels], "mergeable": True,
            "mergeable_state": "clean", "_mentor_pending": False, "head": {"sha": HEAD, "ref": "19.0-repro-1"}, "base": {"ref": base}}


def world(pr, files=LOW):
    """Patches the GitHub calls: one PR, a clean Argus review, green runs, the given diff."""
    run = {"id": 1, "workflow_id": 1, "name": "tests", "status": "completed", "conclusion": "success",
           "created_at": "2026-12-20T01:00:00Z", "path": ".github/workflows/tests.yml"}

    def fake_api(method, path, token, data=None):
        return dict(pr, labels=list(pr["labels"]))

    def fake_pages(path, token, key=None):
        if path.endswith("/commits"):
            return [{"sha": HEAD, "author": {"login": "someone"}}]
        if path.endswith("/reviews"):
            return [{"user": {"login": decide.ARGUS}, "commit_id": HEAD}]
        if "status=" in path:
            return []
        return [run]

    return (mock.patch.object(decide, "api", side_effect=fake_api),
            mock.patch.object(decide, "pages", side_effect=fake_pages),
            mock.patch.object(decide.risk, "pr_files", return_value=files))


def judge(pr, files=LOW, auto=True):
    patches = world(pr, files)
    for p in patches:
        p.start()
        self_stop.append(p)
    try:
        return decide.why_not("o/r", 7, "t", auto)
    finally:
        while self_stop:
            self_stop.pop().stop()


self_stop: list = []


class TestRiskPath(unittest.TestCase):
    def test_off_by_default(self):
        reason, _ = judge(make_pr(), auto=False)
        self.assertEqual(reason, "n-are eticheta automerge")

    def test_low_risk_ignores_wip_and_draft(self):
        reason, pr = judge(make_pr())
        self.assertIsNone(reason)
        self.assertTrue(pr["_by_risk"])

    def test_high_risk_waits_for_a_label(self):
        reason, pr = judge(make_pr(), HIGH)
        self.assertIn("riscul nu e mic", reason)
        self.assertFalse(pr["_by_risk"])

    def test_other_target_branch_waits_for_a_label(self):
        for base in ("main", "staging", "18.0"):
            reason, pr = judge(make_pr(base=base))
            self.assertIn("ținta", reason)
            self.assertFalse(pr["_by_risk"])

    def test_target_branch_can_be_set(self):
        with mock.patch.dict("os.environ", {"AUTO_RISK_BASE": "20.0"}):
            self.assertIn("ținta", judge(make_pr())[0])
            self.assertIsNone(judge(make_pr(base="20.0"))[0])

    def test_labelled_automerge_is_not_tied_to_the_target(self):
        reason, _ = judge(make_pr(("automerge", "argus-ok", "mentor-ok"), draft=False, base="staging"))
        self.assertIsNone(reason)

    def test_not_a_repair_of_hefaistos(self):
        self.assertEqual(judge(make_pr(user="ana"))[0], "n-are eticheta automerge")

    def test_a_repro_never_merges_on_risk(self):
        self.assertEqual(judge(make_pr(title="[19.0][REPRO] m: x"))[0], "n-are eticheta automerge")

    def test_still_stopped_by_pacioli_and_no_merge(self):
        for label in ("needs-pacioli", "no-merge"):
            reason, _ = judge(make_pr(("argus-ok", "mentor-ok", label)))
            self.assertIn(label, reason)

    def test_still_needs_argus(self):
        self.assertEqual(judge(make_pr(("wip", "mentor-ok")))[0], "n-are argus-ok")

    def test_draft_without_mentor_is_promoted_so_mentor_can_run(self):
        reason, pr = judge(make_pr(("wip", "argus-ok")))
        self.assertIsNone(reason)
        self.assertTrue(pr["_by_risk"] and pr["_mentor_pending"])

    def test_ready_without_mentor_waits_for_it(self):
        reason, _ = judge(make_pr(("argus-ok",), draft=False))
        self.assertEqual(reason, "n-are mentor-ok")

    def test_labelled_automerge_still_needs_mentor_on_a_draft_free_pr(self):
        reason, _ = judge(make_pr(("automerge", "argus-ok"), draft=False), auto=False)
        self.assertEqual(reason, "n-are mentor-ok")

    def test_labelled_automerge_keeps_the_old_rules(self):
        reason, _ = judge(make_pr(("automerge", "argus-ok", "mentor-ok", "wip"), draft=False), auto=False)
        self.assertEqual(reason, "are wip")
        reason, pr = judge(make_pr(("automerge", "argus-ok", "mentor-ok"), draft=False), auto=False)
        self.assertIsNone(reason)
        self.assertFalse(pr["_by_risk"])
        self.assertEqual(judge(make_pr(("automerge", "argus-ok", "mentor-ok")), auto=False)[0], "e draft")


class TestReady(unittest.TestCase):
    def go(self, graphql=None, pr=None):
        calls = []

        def fake_api(method, path, token, data=None):
            calls.append((method, path))
            return graphql if path == "/graphql" else None

        with mock.patch.object(decide, "api", side_effect=fake_api):
            text = decide.ready("o/r", pr or make_pr(), "t")
        return text, calls

    def test_draft_and_wip(self):
        text, calls = self.go({"data": {}})
        self.assertEqual([c[1] for c in calls], ["/graphql", "/repos/o/r/issues/7/labels/wip",
                                                 "/repos/o/r/issues/7/comments"])
        self.assertIn("se unește la rularea următoare", text)

    def test_graphql_error_changes_nothing_else(self):
        text, calls = self.go({"errors": [{"message": "nope"}]})
        self.assertEqual([c[1] for c in calls], ["/graphql"])
        self.assertIn("n-am putut", text)

    def test_mentor_pending_says_so(self):
        pr = dict(make_pr(), _mentor_pending=True)
        text, calls = self.go({"data": {}}, pr)
        self.assertIn("pornește Mentor", text)

    def test_only_wip(self):
        _, calls = self.go(pr=make_pr(draft=False))
        self.assertEqual([c[1] for c in calls], ["/repos/o/r/issues/7/labels/wip", "/repos/o/r/issues/7/comments"])


if __name__ == "__main__":
    unittest.main()

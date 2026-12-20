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


BY_AGENT = [{"event": "labeled", "label": {"name": "wip"}, "actor": {"login": decide.HEFAISTOS}}]


def world(pr, files=LOW, events=BY_AGENT, commits=None, commit_files=None, later=None):
    """Patches the GitHub calls: one PR, a clean Argus review, green runs, the given diff."""
    run = {"id": 1, "workflow_id": 1, "name": "tests", "status": "completed", "conclusion": "success",
           "created_at": "2026-12-20T01:00:00Z", "path": ".github/workflows/tests.yml"}

    calls = []

    def fake_api(method, path, token, data=None):
        if "/commits/" in path and "/pulls/" not in path:
            return {"files": commit_files or []}
        calls.append(path)
        answer = dict(pr, labels=list(pr["labels"]))
        if later and len([c for c in calls if c.endswith("/pulls/7")]) > 1:
            answer.update(later(answer))
        return answer

    def fake_pages(path, token, key=None):
        if path.endswith("/commits"):
            return commits or [{"sha": HEAD, "author": {"login": "someone"}}]
        if path.endswith("/reviews"):
            return [{"user": {"login": decide.ARGUS}, "commit_id": HEAD}]
        if path.endswith("/events"):
            return events
        if "status=" in path:
            return []
        return [run]

    return (mock.patch.object(decide, "api", side_effect=fake_api),
            mock.patch.object(decide, "pages", side_effect=fake_pages),
            mock.patch.object(decide.risk, "pr_files", return_value=files))


def judge(pr, files=LOW, auto=True, **kw):
    patches = world(pr, files, **kw)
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

    def test_wip_put_by_a_person_stops_the_risk_path(self):
        by_ana = [{"event": "labeled", "label": {"name": "wip"}, "actor": {"login": "ana"}}]
        reason, _ = judge(make_pr(), events=by_ana)
        self.assertIn("pus de ana", reason)

    def test_wip_with_no_known_author_stops_the_risk_path(self):
        self.assertIn("necunoscut", judge(make_pr(), events=[])[0])

    def test_wip_removed_and_put_again_by_a_person(self):
        events = BY_AGENT + [{"event": "unlabeled", "label": {"name": "wip"}, "actor": {"login": "ana"}},
                             {"event": "labeled", "label": {"name": "wip"}, "actor": {"login": "ana"}}]
        self.assertIn("pus de ana", judge(make_pr(), events=events)[0])

    def test_draft_converted_by_a_person_stops_the_risk_path(self):
        events = BY_AGENT + [{"event": "convert_to_draft", "actor": {"login": "ana"}}]
        self.assertIn("draft pus de ana", judge(make_pr(), events=events)[0])

    def test_draft_converted_then_ready_is_not_a_stop(self):
        events = BY_AGENT + [{"event": "convert_to_draft", "actor": {"login": "ana"}},
                             {"event": "ready_for_review", "actor": {"login": "ana"}}]
        self.assertIsNone(judge(make_pr(), events=events)[0])

    def test_unreadable_events_stop_the_risk_path(self):
        err = decide.urllib.error.HTTPError("u", 403, "no", {}, None)
        patches = world(make_pr())
        for p in patches:
            p.start()
        try:
            with mock.patch.object(decide, "pages", side_effect=lambda path, *a, **k: (_ for _ in ()).throw(err)
                                   if path.endswith("/events") else []):
                reason, _ = decide.why_not("o/r", 7, "t", True)
        finally:
            mock.patch.stopall()
        self.assertTrue(reason)

    def test_a_human_wip_does_not_matter_on_a_labelled_pr(self):
        by_ana = [{"event": "labeled", "label": {"name": "wip"}, "actor": {"login": "ana"}}]
        reason, _ = judge(make_pr(("automerge", "argus-ok", "mentor-ok"), draft=False), events=by_ana)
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


class TestGuards(unittest.TestCase):
    """The recheck of labels, the runs that must exist, the state GitHub gives, Mentor's commits."""

    def labelled(self, **kw):
        return make_pr(("automerge", "argus-ok", "mentor-ok"), draft=False, **kw)

    def no_run(self, workflows, files=LOW):
        """why_not on a head with no run, in a repository with the given workflows."""
        patches = world(self.labelled(), files)
        for p in patches:
            p.start()
        try:
            with mock.patch.object(decide, "pages", side_effect=lambda path, *a, **k: (
                    [{"sha": HEAD, "author": {"login": "someone"}}] if path.endswith("/commits") else
                    [{"user": {"login": decide.ARGUS}, "commit_id": HEAD}] if path.endswith("/reviews") else
                    [{"name": n} for n in workflows] if path.endswith("/actions/workflows") else [])):
                return decide.why_not("o/r", 7, "t")[0]
        finally:
            mock.patch.stopall()

    def test_no_run_at_all_does_not_pass(self):
        self.assertEqual(self.no_run(["Tests", "argus"]), "n-a rulat tests pe ultimul commit")

    def test_a_pr_with_only_docs_needs_no_tests_run(self):
        # paths-ignore of the suites' tests workflow: it never starts on such a PR.
        docs = [{"filename": f} for f in ("mod_a/readme/FISA_CONSULTANT.md", "mod_a/i18n/ro.po", "README.md",
                                          "mod_a/static/description/index.html", "mod_a/images/banner.png",
                                          "mod_a/readme/screenshots/s.png", "scripts/tb.sh")]
        self.assertIsNone(self.no_run(["tests"], docs))

    def test_docs_and_code_still_need_the_tests_run(self):
        for files in ([{"filename": "mod_a/readme/a.md"}, {"filename": "mod_a/models/m.py"}],
                      [{"filename": "mod_a/readme/a.md", "previous_filename": "mod_a/models/m.py"}],
                      [{"filename": "mod_a/data/x.csv"}], []):
            self.assertEqual(self.no_run(["tests"], files), "n-a rulat tests pe ultimul commit", files)

    def test_a_required_workflow_the_repository_lacks_is_not_required(self):
        # The `terrabit` suite has no tests workflow: its PRs must not wait for one forever.
        self.assertIsNone(self.no_run(["argus", "pre-commit"]))

    def test_required_runs_are_configurable(self):
        with mock.patch.dict("os.environ", {"REQUIRED_RUNS": ""}):
            patches = world(self.labelled())
            for p in patches:
                p.start()
            try:
                with mock.patch.object(decide, "pages", side_effect=lambda path, *a, **k: (
                        [{"sha": HEAD, "author": {"login": "someone"}}] if path.endswith("/commits") else
                        [{"user": {"login": decide.ARGUS}, "commit_id": HEAD}] if path.endswith("/reviews") else [])):
                    reason, _ = decide.why_not("o/r", 7, "t")
            finally:
                mock.patch.stopall()
        self.assertIsNone(reason)

    def test_unstable_state_does_not_stop_a_merge(self):
        # The automerge run itself, cancelled runs and a draft make GitHub say `unstable`.
        for state in ("unstable", "draft"):
            pr = self.labelled()
            pr["mergeable_state"] = state
            self.assertIsNone(judge(pr)[0], state)

    def test_label_added_during_the_checks_stops_the_merge(self):
        for label in ("no-merge", "needs-pacioli", "wip"):
            reason, _ = judge(self.labelled(), later=lambda a, label=label: {"labels": a["labels"] + [{"name": label}]})
            self.assertEqual(reason, "are " + label)

    def test_argus_ok_dropped_during_the_checks_stops_the_merge(self):
        reason, _ = judge(self.labelled(), later=lambda a: {"labels": [{"name": "automerge"}, {"name": "mentor-ok"}]})
        self.assertEqual(reason, "n-are argus-ok")

    def test_mentor_ok_dropped_during_the_checks_stops_the_merge(self):
        reason, _ = judge(self.labelled(), later=lambda a: {"labels": [{"name": "automerge"}, {"name": "argus-ok"}]})
        self.assertEqual(reason, "n-are mentor-ok")

    def test_human_wip_or_draft_during_the_checks_stops_the_risk_path(self):
        # Otherwise main() would see wip/draft on a risk PR and lift it with ready().
        pr = make_pr(("argus-ok", "mentor-ok"), draft=False)
        human_wip = [{"event": "labeled", "label": {"name": "wip"}, "actor": {"login": "ana"}}]
        reason, _ = judge(pr, events=human_wip, later=lambda a: {"labels": a["labels"] + [{"name": "wip"}]})
        self.assertEqual(reason, "`wip` pus de ana, nu de agenți")
        human_draft = [{"event": "convert_to_draft", "actor": {"login": "ana"}}]
        reason, _ = judge(pr, events=human_draft, later=lambda a: {"draft": True})
        self.assertEqual(reason, "draft pus de ana, nu de agenți")

    def test_agent_wip_seen_again_still_promotes(self):
        reason, pr = judge(make_pr())
        self.assertIsNone(reason)
        self.assertTrue(pr["draft"])

    def test_closed_during_the_checks_stops_the_merge(self):
        self.assertEqual(judge(self.labelled(), later=lambda a: {"state": "closed"})[0], "nu e deschis")

    def test_mentor_commit_with_only_sheets_is_skipped_by_the_argus_rule(self):
        commits = [{"sha": "a" * 40, "author": {"login": "someone"}}, {"sha": "m" * 40, "author": {"login": decide.MENTOR}}]
        pr = self.labelled()
        pr["head"] = {"sha": "m" * 40, "ref": "19.0-repro-1"}
        files = [{"filename": "mod_a/readme/FISA_CONSULTANT.md"}, {"filename": "mod_a/static/description/s.png"}]
        patches = world(pr, commits=commits, commit_files=files)
        for p in patches:
            p.start()
        try:
            with mock.patch.object(decide, "pages", side_effect=lambda path, *a, **k: (
                    commits if path.endswith("/commits") else
                    [{"user": {"login": decide.ARGUS}, "commit_id": "a" * 40}] if path.endswith("/reviews") else
                    [] if "status=" in path else
                    [{"id": 1, "workflow_id": 1, "name": "tests", "status": "completed", "conclusion": "success",
                      "created_at": "2026-12-20T01:00:00Z", "path": "x/tests.yml"}])):
                reason, _ = decide.why_not("o/r", 7, "t")
        finally:
            mock.patch.stopall()
        self.assertIsNone(reason)

    def test_mentor_commit_that_touches_code_needs_argus(self):
        for files in ([{"filename": "mod_a/models/m.py"}], [{"filename": "mod_a/readme/a.md"}, {"filename": "mod_a/models/m.py"}],
                      [], [{"filename": "mod_a/readme/a.md", "previous_filename": "mod_a/security/ir.model.access.csv"}]):
            commits = [{"sha": "a" * 40, "author": {"login": "someone"}}, {"sha": "m" * 40, "author": {"login": decide.MENTOR}}]
            patches = world(self.labelled(), commits=commits, commit_files=files)
            for p in patches:
                p.start()
            try:
                with mock.patch.object(decide, "pages", side_effect=lambda path, *a, **k: (
                        commits if path.endswith("/commits") else
                        [{"user": {"login": decide.ARGUS}, "commit_id": "a" * 40}] if path.endswith("/reviews") else [])):
                    reason, _ = decide.why_not("o/r", 7, "t")
            finally:
                mock.patch.stopall()
            self.assertEqual(reason, "ultimul commit al autorului n-are review Argus", files)

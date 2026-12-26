"""Tests of the decision to merge a PR on its risk alone (automerge/decide.py, AUTO_RISK_LOW).

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import re
import sys
import tempfile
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
    def go(self, graphql=None, pr=None, fresh=None, events=BY_AGENT):
        calls = []
        pr = pr or make_pr()

        def fake_api(method, path, token, data=None):
            if method == "GET":
                return dict(fresh or pr)
            calls.append((method, path))
            return graphql if path == "/graphql" else None

        with mock.patch.object(decide, "api", side_effect=fake_api), \
                mock.patch.object(decide, "pages", side_effect=lambda path, *a, **k: events):
            text = decide.ready("o/r", pr, "t", "r")
        return text, calls

    def test_wip_put_by_a_person_during_the_checks_is_kept(self):
        # why_not saw only the agent's wip; a person put it again before ready() ran.
        events = BY_AGENT + [{"event": "unlabeled", "label": {"name": "wip"}, "actor": {"login": "x"}},
                             {"event": "labeled", "label": {"name": "wip"}, "actor": {"login": "ana"}}]
        text, calls = self.go({"data": {}}, events=events)
        self.assertEqual(calls, [])
        self.assertIn("pus de ana", text)

    def test_draft_made_by_a_person_during_the_checks_is_kept(self):
        events = BY_AGENT + [{"event": "convert_to_draft", "actor": {"login": "ana"}}]
        text, calls = self.go({"data": {}}, events=events)
        self.assertEqual(calls, [])
        self.assertIn("draft pus de ana", text)

    def test_no_merge_added_during_the_checks(self):
        fresh = make_pr(("argus-ok", "mentor-ok", "wip", "no-merge"))
        text, calls = self.go({"data": {}}, fresh=fresh)
        self.assertEqual(calls, [])
        self.assertIn("no-merge", text)

    def test_new_commit_during_the_checks(self):
        fresh = dict(make_pr(), head={"sha": "n" * 40, "ref": "19.0-repro-1"})
        text, calls = self.go({"data": {}}, fresh=fresh)
        self.assertEqual(calls, [])
        self.assertIn("commit nou", text)

    def test_only_what_is_still_there_is_lifted(self):
        # The agent's wip was already taken off: only the draft is lifted.
        text, calls = self.go({"data": {}}, fresh=make_pr(("argus-ok", "mentor-ok")))
        self.assertEqual([c[1] for c in calls], ["/graphql", "/repos/o/r/issues/7/comments"])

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


class TestRequiredRunSuccess(unittest.TestCase):
    """A required workflow passes only as `success`, on the run and on each of its jobs."""

    def judge_with(self, conclusion="success", jobs=None, event="pull_request"):
        run = {"id": 1, "workflow_id": 1, "name": "tests", "status": "completed", "conclusion": conclusion, "event": event,
               "created_at": "2026-12-20T01:00:00Z", "path": ".github/workflows/tests.yml"}
        jobs = [{"name": "test", "conclusion": "success"}] if jobs is None else jobs
        pr = make_pr(("automerge", "argus-ok", "mentor-ok"), draft=False)
        patches = world(pr)
        for p in patches:
            p.start()
        try:
            with mock.patch.object(decide, "pages", side_effect=lambda path, *a, **k: (
                    [{"sha": HEAD, "author": {"login": "someone"}}] if path.endswith("/commits") else
                    [{"user": {"login": decide.ARGUS}, "commit_id": HEAD}] if path.endswith("/reviews") else
                    jobs if path.endswith("/jobs") else [] if "status=" in path else [run])):
                return decide.why_not("o/r", 7, "t")[0]
        finally:
            mock.patch.stopall()

    def test_success_passes(self):
        self.assertIsNone(self.judge_with())

    def test_skipped_or_neutral_run_does_not_pass(self):
        for conclusion in ("skipped", "neutral"):
            self.assertIn(f"tests s-a terminat cu {conclusion}, nu success", self.judge_with(conclusion))

    def test_job_skipped_by_an_if_does_not_pass(self):
        jobs = [{"name": "unreleased-deps", "conclusion": "success"}, {"name": "test", "conclusion": "skipped"}]
        self.assertIn("jobul test din tests e skipped", self.judge_with(jobs=jobs))

    MATRIX = "test (${{ matrix.name }})"

    def shards(self, plan="success", gate="success", matrix="skipped", extra=()):
        jobs = [{"name": "Detect unreleased dependencies", "conclusion": "success"},
                {"name": "Plan test shards", "conclusion": plan},
                {"name": "tests passed", "conclusion": gate},
                {"name": self.MATRIX, "conclusion": matrix}]
        return [j for j in jobs if j["conclusion"] != "absent"] + list(extra)

    def test_empty_matrix_passes_when_plan_and_gate_succeeded(self):
        self.assertIsNone(self.judge_with(jobs=self.shards()))

    def test_empty_matrix_needs_plan_and_gate(self):
        for name in ("plan", "gate"):
            for conclusion in ("failure", "cancelled", "skipped", "neutral", None, "absent"):
                reason = self.judge_with(jobs=self.shards(**{name: conclusion}))
                self.assertIsNotNone(reason, (name, conclusion))

    def test_matrix_that_did_not_end_well_still_blocks(self):
        for conclusion in ("failure", "cancelled", "neutral", None):
            reason = self.judge_with(jobs=self.shards(matrix=conclusion))
            self.assertIn(f"jobul {self.MATRIX} din tests e {conclusion}", reason)

    def test_only_the_unexpanded_matrix_job_may_be_skipped(self):
        for name in ("test (website)", "test", "lint"):
            reason = self.judge_with(jobs=self.shards(extra=[{"name": name, "conclusion": "skipped"}]))
            self.assertIn(f"jobul {name} din tests e skipped", reason)

    def test_empty_matrix_does_not_excuse_a_run_that_did_not_succeed(self):
        for conclusion in ("failure", "cancelled", "skipped"):
            self.assertIsNotNone(self.judge_with(conclusion, jobs=self.shards()), conclusion)

    def with_coverage(self, conclusion="skipped", shard="success", **kw):
        """The jobs of a suite's tests run: a shard that ran, the gate, and `coverage`."""
        jobs = self.shards(matrix="absent", **kw)
        return jobs + [{"name": "test (website)", "conclusion": shard}, {"name": "coverage", "conclusion": conclusion}]

    def test_coverage_skipped_on_a_pull_request_passes(self):
        self.assertIsNone(self.judge_with(jobs=self.with_coverage()))

    def test_coverage_and_empty_matrix_skipped_together_pass(self):
        coverage = [{"name": "coverage", "conclusion": "skipped"}]
        self.assertIsNone(self.judge_with(jobs=self.shards(extra=coverage)))

    def test_coverage_skipped_on_another_event_blocks(self):
        for event in ("schedule", "workflow_dispatch", "push", "pull_request_target", None):
            reason = self.judge_with(jobs=self.with_coverage(), event=event)
            self.assertIn("jobul coverage din tests e skipped", reason or "", event)

    def test_coverage_skipped_needs_plan_and_gate(self):
        for name in ("plan", "gate"):
            for conclusion in ("failure", "cancelled", "skipped", "neutral", None, "absent"):
                reason = self.judge_with(jobs=self.with_coverage(**{name: conclusion}))
                self.assertIsNotNone(reason, (name, conclusion))

    def test_coverage_that_did_not_end_well_blocks(self):
        for conclusion in ("failure", "cancelled", "neutral", None):
            reason = self.judge_with(jobs=self.with_coverage(conclusion))
            self.assertIn(f"jobul coverage din tests e {conclusion}", reason or "")

    def test_skipped_coverage_does_not_excuse_another_job(self):
        reason = self.judge_with(jobs=self.with_coverage(shard="skipped"))
        self.assertIn("jobul test (website) din tests e skipped", reason or "")
        for name in ("Coverage", "coverage (website)", "lint"):
            jobs = self.with_coverage() + [{"name": name, "conclusion": "skipped"}]
            self.assertIn(f"jobul {name} din tests e skipped", self.judge_with(jobs=jobs) or "")

    def test_run_with_no_job_does_not_pass(self):
        self.assertIn("n-are niciun job", self.judge_with(jobs=[]))

    def test_other_workflows_may_still_be_skipped(self):
        other = {"id": 2, "workflow_id": 2, "name": "mentor", "status": "completed", "conclusion": "skipped",
                 "created_at": "2026-12-20T01:00:00Z", "path": ".github/workflows/mentor.yml"}
        run = {"id": 1, "workflow_id": 1, "name": "tests", "status": "completed", "conclusion": "success",
               "created_at": "2026-12-20T01:00:00Z", "path": ".github/workflows/tests.yml"}
        pr = make_pr(("automerge", "argus-ok", "mentor-ok"), draft=False)
        for p in world(pr):
            p.start()
        try:
            with mock.patch.object(decide, "pages", side_effect=lambda path, *a, **k: (
                    [{"sha": HEAD, "author": {"login": "someone"}}] if path.endswith("/commits") else
                    [{"user": {"login": decide.ARGUS}, "commit_id": HEAD}] if path.endswith("/reviews") else
                    [{"name": "test", "conclusion": "success"}] if path.endswith("/jobs") else
                    [] if "status=" in path else [run, other])):
                self.assertIsNone(decide.why_not("o/r", 7, "t")[0])
        finally:
            mock.patch.stopall()


def closed(number, merged="2026-12-20T09:00:00Z", updated="2026-12-20T09:00:01Z", user=decide.HEFAISTOS):
    return {"number": number, "merged_at": merged, "updated_at": updated, "user": {"login": user}}


class TestDailyLimit(unittest.TestCase):
    """At most RISK_DAILY_LIMIT merges on risk per UTC day, counted from the merge comments."""

    def count(self, prs, comments):
        def fake_pages(path, token, key=None):
            if "/pulls?" in path:
                return iter(prs)
            return comments.get(int(path.split("/")[-2]), [])

        with mock.patch.object(decide, "pages", side_effect=fake_pages), \
                mock.patch.object(decide, "today", return_value="2026-12-20"):
            return decide.merged_by_risk_today("o/r", "t")

    def test_counts_marker_and_old_text_only_today(self):
        prs = [closed(1), closed(2), closed(3), closed(4, merged=None), closed(5, user="ana"),
               closed(6, merged="2026-12-19T23:00:00Z"), closed(7, updated="2026-12-19T22:00:00Z")]
        risk = [{"body": "Merge automat ...\n\n" + decide.RISK_MARK}]
        comments = {1: risk, 2: [{"body": "Merge automat pe `x`: " + decide.RISK_TEXT + " `automerge`"}],
                    3: [{"body": "Merge automat pe `x`: eticheta `automerge`"}], 4: risk, 5: risk, 6: risk, 7: risk}
        self.assertEqual(self.count(prs, comments), 2)

    def test_stops_at_the_first_pr_updated_before_today(self):
        prs = [closed(1, updated="2026-12-19T22:00:00Z"), closed(2)]
        self.assertEqual(self.count(prs, {2: [{"body": decide.RISK_MARK}]}), 0)

    def test_limit_from_env(self):
        with mock.patch.dict("os.environ", {"RISK_DAILY_LIMIT": "5"}):
            self.assertEqual(decide.risk_daily_limit(), 5)
        with mock.patch.dict("os.environ", {"RISK_DAILY_LIMIT": ""}):
            self.assertEqual(decide.risk_daily_limit(), 3)
        with mock.patch.dict("os.environ", {"RISK_DAILY_LIMIT": "x"}):
            self.assertEqual(decide.risk_daily_limit(), 3)

    def run_main(self, merged_today, limit="2", numbers=("7",), by_risk=True, count_error=False, **env_more):
        """`by_risk`: a bool for every PR, or the set of the numbers that merge on risk."""
        posted = []

        def fake_why_not(repo, number, read, auto=False):
            on_risk = by_risk if isinstance(by_risk, bool) else number in by_risk
            return None, dict(make_pr(draft=False, labels=("argus-ok", "mentor-ok")), number=number, _by_risk=on_risk)

        def fake_api(method, path, token, data=None):
            posted.append((method, path, data))
            return {}

        def fake_count(repo, read):
            if count_error:
                raise decide.urllib.error.HTTPError("u", 403, "no", {}, None)
            return merged_today

        env = {"READ_TOKEN": "r", "MERGE_TOKEN": "m", "RISK_DAILY_LIMIT": limit, "GITHUB_STEP_SUMMARY": "",
               "GITHUB_OUTPUT": "", "DEFER_RISK": "", **env_more}
        with mock.patch.dict("os.environ", env), \
                mock.patch.object(decide.sys, "argv", ["decide.py", "o/r", *numbers]), \
                mock.patch.object(decide, "why_not", side_effect=fake_why_not), \
                mock.patch.object(decide, "api", side_effect=fake_api), \
                mock.patch.object(decide, "merged_by_risk_today", side_effect=fake_count) as counter, \
                mock.patch("builtins.print") as out:
            decide.main()
        return out.call_args[0][0], posted, counter

    def test_under_the_limit_merges_and_marks_the_comment(self):
        text, posted, _ = self.run_main(1)
        self.assertIn("unit pe", text)
        comment = [d for m, p, d in posted if p.endswith("/comments")][0]["body"]
        self.assertIn(decide.RISK_MARK, comment)
        self.assertIn(decide.RISK_TEXT, comment)

    def test_at_the_limit_does_not_merge(self):
        text, posted, _ = self.run_main(2)
        self.assertIn("limita de 2 merge-uri pe risc", text)
        self.assertEqual(posted, [])

    def test_merges_of_this_run_count_too(self):
        text, posted, counter = self.run_main(1, numbers=("7", "8"))
        self.assertEqual(counter.call_count, 1)
        self.assertIn("#7: unit pe", text)
        self.assertIn("#8: nu se unește, limita", text)

    def test_zero_means_no_limit(self):
        text, _, counter = self.run_main(99, limit="0")
        self.assertIn("unit pe", text)
        counter.assert_not_called()

    def test_labelled_merge_is_not_counted_nor_marked(self):
        text, posted, counter = self.run_main(99, by_risk=False)
        self.assertIn("unit pe", text)
        counter.assert_not_called()
        comment = [d for m, p, d in posted if p.endswith("/comments")][0]["body"]
        self.assertNotIn(decide.RISK_MARK, comment)

    def test_unreadable_count_does_not_merge(self):
        text, posted, _ = self.run_main(0, count_error=True)
        self.assertIn("nu pot număra", text)
        self.assertEqual(posted, [])

    def deferred(self, **kw):
        with tempfile.NamedTemporaryFile("r") as out:
            text, posted, counter = self.run_main(99, DEFER_RISK="1", GITHUB_OUTPUT=out.name, **kw)
            return text, posted, counter, out.read()

    def test_deferred_risk_merge_is_left_to_the_risk_job(self):
        text, posted, counter, out = self.deferred()
        self.assertIn("coada merge-urilor pe risc", text)
        self.assertEqual(posted, [])
        counter.assert_not_called()
        self.assertEqual(out, "risk=7\nrest=\n")

    def test_labelled_merge_is_not_deferred(self):
        text, posted, _, out = self.deferred(numbers=("7", "8"), by_risk={7})
        self.assertIn("#8: unit pe", text)
        self.assertEqual([p for m, p, _ in posted if m == "PUT"], ["/repos/o/r/pulls/8/merge"])
        self.assertEqual(out, "risk=7\nrest=8\n")

    def test_without_a_limit_nothing_is_deferred(self):
        text, _, _, out = self.deferred(limit="0")
        self.assertIn("unit pe", text)
        self.assertEqual(out, "risk=\nrest=7\n")


class TestWorkflowQueues(unittest.TestCase):
    """Only the merges on risk share a queue in the repository: a shared one for every run filled
    up (GitHub keeps 100 waiting runs and fails the others). Per branch only the newest run waits;
    every merge on risk keeps its place."""

    def test_groups(self):
        text = (Path(__file__).resolve().parent.parent / ".github/workflows/automerge.yml").read_text()
        merge, risk = text.split("\n  merge:\n")[1].split("\n  risk:\n")
        group = re.compile(r"^      group: (.*)$", re.MULTILINE)
        self.assertEqual(group.findall(merge),
                         ["automerge-${{ github.event.workflow_run.head_branch || github.head_ref }}"])
        self.assertIn('DEFER_RISK: "1"', merge)
        self.assertEqual(group.findall(risk), ["automerge-risk-${{ github.repository }}"])
        self.assertNotIn("DEFER_RISK", risk)
        settings = re.compile(r"^      (cancel-in-progress|queue): (.*)$", re.MULTILINE)
        self.assertEqual(settings.findall(merge), [("cancel-in-progress", "false")])
        self.assertEqual(settings.findall(risk), [("cancel-in-progress", "false"), ("queue", "max")])

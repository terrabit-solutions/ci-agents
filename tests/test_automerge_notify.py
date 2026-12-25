"""Tests of the notice for the person in charge of a PR (automerge/notify.py).

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "automerge"))
import notify  # noqa: E402


def user(login, kind="User"):
    return {"login": login, "type": kind}


def pr(title="[19.0][FIX] m: x", state="open", draft=False, sha="a" * 40, author="app/hefaistos-terrabit"):
    return {"title": title, "state": state, "draft": draft, "head": {"sha": sha}, "user": {"login": author}}


def run(wid, status="completed", conclusion="success", created="2026-12-20T01:00:00Z", path=".github/workflows/t.yml"):
    return {"workflow_id": wid, "id": wid * 100, "name": f"w{wid}", "status": status, "conclusion": conclusion,
            "created_at": created, "path": path}


def job(name="argus / review", conclusion="failure", failed=("Set up job",), steps=("Set up job", "Review")):
    return {"name": name, "conclusion": conclusion, "runner_name": "vm-agent-5",
            "steps": [{"name": s, "conclusion": "failure" if s in failed else "skipped"} for s in steps]}


CLEAN = {"argus-ok", "mentor-ok"}
GREEN = ("green", "")


class TestIssueNumber(unittest.TestCase):
    def test_closing_keyword_in_body(self):
        self.assertEqual(notify.issue_number("Fixes #361: the test", "19.0-repro-999"), 361)

    def test_branch_when_body_has_none(self):
        self.assertEqual(notify.issue_number("no link", "19.0-repro-3228"), 3228)
        self.assertEqual(notify.issue_number(None, "19.0-fix-402"), 402)

    def test_none(self):
        self.assertIsNone(notify.issue_number("", "19.0-fix-something"))

    def test_quoted_keyword_is_ignored(self):
        body = "> Fixes #12 (from the report)\n  > closes #13\nThe repair."
        self.assertEqual(notify.issue_number(body, "19.0-repro-361"), 361)

    def test_last_unquoted_keyword_wins(self):
        body = "Like the fix of #5 (fixes #5 in 18.0).\n> Fixes #12\nFixes #361"
        self.assertEqual(notify.issue_number(body, "19.0-repro-999"), 361)


class TestOwners(unittest.TestCase):
    def test_assignees_first(self):
        issue = {"assignees": [user("ana"), user("bot", "Bot")], "user": user("dhongu"), "author_association": "OWNER"}
        self.assertEqual(notify.owners(issue, "x"), ["ana"])

    def test_author_when_unassigned(self):
        for assoc in ("MEMBER", "OWNER", "COLLABORATOR"):
            issue = {"assignees": [], "user": user("dhongu"), "author_association": assoc}
            self.assertEqual(notify.owners(issue, "x"), ["dhongu"])

    def test_outside_author_falls_back(self):
        for assoc in ("CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE", None):
            issue = {"assignees": [], "user": user("stranger"), "author_association": assoc}
            self.assertEqual(notify.owners(issue, "dhongu"), ["dhongu"])

    def test_bot_author_falls_back(self):
        issue = {"assignees": [], "user": user("hefaistos[bot]", "Bot")}
        self.assertEqual(notify.owners(issue, "dhongu"), ["dhongu"])

    def test_no_issue(self):
        self.assertEqual(notify.owners(None, "dhongu"), ["dhongu"])


class TestCiState(unittest.TestCase):
    def test_green_skipped_counts(self):
        self.assertEqual(notify.ci_state([run(1), run(2, conclusion="skipped")]), ("green", ""))

    def test_red(self):
        self.assertEqual(notify.ci_state([run(1), run(2, conclusion="failure")])[0], "red")

    def test_pending_wins_over_red(self):
        self.assertEqual(notify.ci_state([run(1, conclusion="failure"), run(2, status="in_progress")])[0], "pending")

    def test_newer_run_of_a_workflow_replaces_the_older(self):
        runs = [run(1, conclusion="failure", created="2026-12-20T01:00:00Z"), run(1, created="2026-12-20T02:00:00Z")]
        self.assertEqual(notify.ci_state(runs)[0], "green")

    def test_own_runs_ignored(self):
        runs = [run(1), run(2, status="in_progress", path=".github/workflows/automerge.yml")]
        self.assertEqual(notify.ci_state(runs)[0], "green")


class TestRunnerFailures(unittest.TestCase):
    def go(self, runs, jobs):
        """jobs: run id -> list of jobs, or an HTTPError to raise."""
        def fake_pages(path, token, key=None):
            found = jobs[int(path.split("/")[-2])]
            if isinstance(found, Exception):
                raise found
            return found

        with mock.patch.object(notify.decide, "pages", side_effect=fake_pages):
            return notify.runner_failures("o/r", runs, "r")

    def test_died_in_set_up_job(self):
        out = self.go([run(1), run(2, conclusion="failure")], {200: [job(), job("argus / codex", "success", ())]})
        self.assertEqual(out, "argus / review (runner vm-agent-5)")

    def test_no_step_at_all(self):
        self.assertTrue(self.go([run(2, conclusion="failure")], {200: [job(steps=())]}))

    def test_failed_in_its_own_step(self):
        self.assertEqual(self.go([run(2, conclusion="failure")], {200: [job(failed=("Review",))]}), "")

    def test_one_real_failure_keeps_it_red(self):
        runs = [run(2, conclusion="failure"), run(3, conclusion="failure")]
        self.assertEqual(self.go(runs, {200: [job()], 300: [job("tests", failed=("Run tests",))]}), "")

    def test_cancelled_sibling_is_not_a_cause(self):
        self.assertTrue(self.go([run(2, conclusion="failure")], {200: [job(), job("codex", "cancelled", ())]}))

    def test_cancelled_run_is_not_the_runner(self):
        self.assertEqual(self.go([run(2, conclusion="cancelled")], {200: [job("x", "cancelled", ())]}), "")

    def test_run_without_jobs_or_unreadable(self):
        import urllib.error
        self.assertEqual(self.go([run(2, conclusion="startup_failure")], {200: []}), "")
        err = urllib.error.HTTPError("x", 403, "x", {}, None)
        self.assertEqual(self.go([run(2, conclusion="failure")], {200: err}), "")

    def test_older_run_of_the_workflow_is_not_read(self):
        runs = [run(1, conclusion="failure", created="2026-12-20T01:00:00Z"), run(1, created="2026-12-20T02:00:00Z")]
        self.assertEqual(self.go(runs, {}), "")


class TestReasons(unittest.TestCase):
    def test_runner_failure_is_not_a_red_ci(self):
        out = notify.reasons(pr(), {"argus-ok"}, ("infra", "argus / review (runner vm-agent-5)"))
        self.assertEqual(list(out), ["ci-infra"])
        self.assertIn("argus / review (runner vm-agent-5)", out["ci-infra"])
        self.assertIn("Nu ține de codul PR-ului", out["ci-infra"])

    def test_ready_for_a_person(self):
        out = notify.reasons(pr(), CLEAN | {"wip", "risk-low"}, GREEN)
        self.assertEqual(list(out), ["ready"])
        self.assertIn("scoate `wip`", out["ready"])
        self.assertIn("risc mic", out["ready"])

    def test_risk_high_noted(self):
        self.assertIn("risc mare", notify.reasons(pr(), CLEAN | {"risk-high"}, GREEN)["ready"])

    def test_automerge_label_means_no_person(self):
        self.assertEqual(notify.reasons(pr(), CLEAN | {"automerge"}, GREEN), {})

    def test_mentor_skip_is_enough(self):
        self.assertIn("ready", notify.reasons(pr(), {"argus-ok", "mentor-skip"}, GREEN))

    def test_not_ready_without_mentor_or_with_pending_ci(self):
        self.assertEqual(notify.reasons(pr(), {"argus-ok"}, GREEN), {})
        self.assertEqual(notify.reasons(pr(), CLEAN, ("pending", "w1")), {})

    def test_red_ci_on_a_fix(self):
        self.assertEqual(list(notify.reasons(pr(), {"argus-ok"}, ("red", "w1 (failure)"))), ["ci-red"])

    def test_red_ci_on_a_repro_is_expected(self):
        self.assertEqual(notify.reasons(pr("[19.0][REPRO] m: x"), {"argus-ok"}, ("red", "w1")), {})

    def test_repro_is_never_ready(self):
        self.assertEqual(notify.reasons(pr("[19.0][REPRO] m: x"), CLEAN, GREEN), {})

    def test_pacioli(self):
        out = notify.reasons(pr(), CLEAN | {"needs-pacioli"}, GREEN)
        self.assertEqual(list(out), ["pacioli"])

    def test_closed_or_no_merge(self):
        self.assertEqual(notify.reasons(pr(state="closed"), CLEAN, GREEN), {})
        self.assertEqual(notify.reasons(pr(), CLEAN | {"no-merge"}, GREEN), {})


class TestSay(unittest.TestCase):
    def go(self, existing, found, who=("ana",)):
        calls = []

        def fake_api(method, path, token, data=None):
            calls.append((path, data))

        with mock.patch.object(notify.decide, "pages", return_value=[{"body": existing}]), \
                mock.patch.object(notify.decide, "api", side_effect=fake_api):
            lines = notify.say("o/r", 5, pr(sha="b" * 40), list(who), found, "t", "r")
        return lines, calls

    def test_posts_comment_review_and_assignee(self):
        lines, calls = self.go("", {"ready": "Gata."})
        paths = [p for p, _ in calls]
        self.assertEqual(paths, ["/repos/o/r/issues/5/comments", "/repos/o/r/pulls/5/requested_reviewers",
                                 "/repos/o/r/issues/5/assignees"])
        self.assertIn("@ana", calls[0][1]["body"])
        self.assertIn("<!-- tb-notify:ready:bbbbbbbbb -->", calls[0][1]["body"])
        self.assertIn("anunțat", lines[-1])

    def test_why_only_when_given(self):
        _, calls = self.go("", {"ready": "Gata."})
        self.assertIn("@ana, e nevoie de tine aici:", calls[0][1]["body"])
        with mock.patch.object(notify.decide, "pages", return_value=[]), \
                mock.patch.object(notify.decide, "api") as api:
            notify.say("o/r", 5, pr(), ["ana"], {"ready": "Gata."}, "t", "r", why=notify.MINE)
        self.assertIn("@ana, e nevoie de tine aici (bug-ul e al tău):", api.call_args_list[0].args[3]["body"])

    def test_without_assign_only_the_comment(self):
        with mock.patch.object(notify.decide, "pages", return_value=[]), \
                mock.patch.object(notify.decide, "api") as api:
            notify.say("o/r", 5, pr(), ["ana"], {"ci-infra": "Runner."}, "t", "r", assign=False)
        self.assertEqual([c.args[1] for c in api.call_args_list], ["/repos/o/r/issues/5/comments"])

    def test_same_reason_same_commit_is_not_repeated(self):
        lines, calls = self.go("<!-- tb-notify:ready:bbbbbbbbb -->", {"ready": "Gata."})
        self.assertEqual(calls, [])
        self.assertIn("spus deja", lines[0])

    def test_new_commit_is_announced_again(self):
        _, calls = self.go("<!-- tb-notify:ready:aaaaaaaaa -->", {"ready": "Gata."})
        self.assertTrue(calls)

    def test_pacioli_once_for_all_commits(self):
        _, calls = self.go("<!-- tb-notify:pacioli:- -->", {"pacioli": "Contabil."})
        self.assertEqual(calls, [])

    def test_refused_review_does_not_stop(self):
        import urllib.error

        def fake_api(method, path, token, data=None):
            if "requested_reviewers" in path:
                raise urllib.error.HTTPError(path, 422, "x", {}, None)

        with mock.patch.object(notify.decide, "pages", return_value=[]), \
                mock.patch.object(notify.decide, "api", side_effect=fake_api):
            lines = notify.say("o/r", 5, pr(), ["ana"], {"ready": "Gata."}, "t", "r")
        self.assertTrue(any("refuzat" in line for line in lines))
        self.assertTrue(any("anunțat" in line for line in lines))


class TestMain(unittest.TestCase):
    def go(self, body, jobs, labels=(), issue=None):
        posted = []
        head = {"title": "[19.0][FIX] m: x", "state": "open", "draft": False, "body": body, "user": user("bot"),
                "head": {"sha": "c" * 40, "ref": "19.0-fix-x"}, "labels": [{"name": n} for n in labels]}

        def fake_api(method, path, token, data=None):
            if method == "POST":
                posted.append((path, data))
            return head if "/pulls/" in path else issue

        def fake_pages(path, token, key=None):
            return {"workflow_runs": [run(2, conclusion="failure")], "jobs": jobs}.get(key, [])

        with mock.patch.object(notify.decide, "api", side_effect=fake_api), \
                mock.patch.object(notify.decide, "pages", side_effect=fake_pages), \
                mock.patch.object(sys, "argv", ["notify.py", "o/r", "5"]), \
                mock.patch.dict("os.environ", {"READ_TOKEN": "r", "FALLBACK_USER": "admin"}, clear=True), \
                mock.patch("builtins.print"):
            notify.main()
        return posted

    def test_runner_failure_goes_to_the_fallback_alone(self):
        issue = {"assignees": [user("ana")], "user": user("ana"), "author_association": "MEMBER"}
        posted = self.go("Fixes #7", [job()], issue=issue)
        self.assertEqual([p for p, _ in posted], ["/repos/o/r/issues/5/comments"])
        self.assertIn("@admin, e nevoie de tine aici:", posted[0][1]["body"])
        self.assertIn("<!-- tb-notify:ci-infra:ccccccccc -->", posted[0][1]["body"])
        self.assertNotIn("ana", posted[0][1]["body"])

    def test_runner_failure_and_pacioli_are_two_notices(self):
        issue = {"assignees": [user("ana")], "user": user("ana"), "author_association": "MEMBER"}
        posted = self.go("Fixes #7", [job()], labels=("needs-pacioli",), issue=issue)
        bodies = [d["body"] for p, d in posted if p.endswith("/comments")]
        self.assertEqual(len(bodies), 2)
        self.assertIn("@admin", bodies[0])
        self.assertIn("@ana, e nevoie de tine aici (bug-ul e al tău):", bodies[1])

    def test_red_ci_without_an_issue_is_not_called_your_bug(self):
        posted = self.go("", [job(failed=("Review",))])
        self.assertIn("@admin, e nevoie de tine aici:", posted[0][1]["body"])
        self.assertIn("tb-notify:ci-red", posted[0][1]["body"])

    def test_red_ci_with_an_issue_is_the_owners_bug(self):
        issue = {"assignees": [user("ana")], "user": user("ana"), "author_association": "MEMBER"}
        posted = self.go("Fixes #7", [job(failed=("Review",))], issue=issue)
        self.assertIn("@ana, e nevoie de tine aici (bug-ul e al tău):", posted[0][1]["body"])


if __name__ == "__main__":
    unittest.main()

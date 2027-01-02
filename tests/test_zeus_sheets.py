"""Tests of zeus/sheets.py: which red PR gets its sheet written at night, and when none does.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import datetime
import importlib.util
import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("zeus_sheets", ROOT / "zeus" / "sheets.py")
sheets = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sheets)

REPO = "terrabit-solutions/suite"
NIGHT = "2026-12-24T22:00:00Z"  # 00:00 in Romania
HOUR = datetime.timedelta(hours=1)
FINDINGS = [{"steps": [{"name": sheets.FINDINGS_STEP, "conclusion": "failure"}]}]
TECHNICAL = [{"steps": [{"name": "Install Claude Code", "conclusion": "failure"}]}]


def pull(number, labels=(), created="2026-12-20T10:00:00Z", **extra):
    data = {
        "number": number,
        "title": f"PR {number}",
        "labels": [{"name": name} for name in labels],
        "created_at": created,
        "draft": False,
        "base": {"ref": "19.0"},
        "head": {"ref": f"19.0-fix-{number}", "sha": f"sha{number}", "repo": {"full_name": REPO}},
    }
    data.update(extra)
    return data


def review(conclusion="failure", created="2026-12-24T18:00:00Z", status="completed"):
    return {"id": 1, "status": status, "conclusion": conclusion, "created_at": created}


def labelled(number, created="2026-12-24T20:00:00Z", actor="hefaistos-terrabit[bot]", name=sheets.LABEL):
    return {
        "event": "labeled",
        "label": {"name": name},
        "actor": {"login": actor},
        "created_at": created,
        "issue": {"number": number},
    }


class FakeGitHub:
    def __init__(self, pulls=(), run=None, jobs=FINDINGS, events=(), tonight=(), active=(), conflicts=()):
        self._pulls, self._run, self._jobs = list(pulls), run or review(), jobs
        self._events, self._tonight, self._active = list(events), list(tonight), list(active)
        self.labels = []
        self._conflicts = dict(conflicts)  # number -> what GitHub says of "mergeable"

    def pulls(self, version):
        return self._pulls

    def mergeable(self, number):
        return self._conflicts.get(number, True)

    def last_review(self, sha):
        return self._run

    def jobs(self, run_id):
        return self._jobs

    def events(self, number):
        return self._events

    def events_since(self, since):
        return self._tonight

    def active_runs(self, workflow):
        return self._active or self.labels

    def add_label(self, number, token):
        self.labels.append((number, token))


class TestChoice(unittest.TestCase):
    def choose(self, github):
        chosen, skipped = sheets.choose(
            github, github.pulls("19.0"), REPO, "19.0", sheets.queue.parse_time(NIGHT), HOUR
        )
        return chosen and chosen["number"], {p["number"]: reason for p, reason in skipped}

    def test_oldest_red_pr(self):
        github = FakeGitHub([pull(2, created="2026-12-22T10:00:00Z"), pull(1)])
        self.assertEqual(self.choose(github)[0], 1)

    def test_labels_leave_it_out(self):
        for label in ("WIP", "wip", "mentor-skip", "mentor-ok", "automerge", "no-merge", "mentor-full"):
            with self.subTest(label=label):
                self.assertIsNone(self.choose(FakeGitHub([pull(1, [label])]))[0])

    def test_draft_fork_other_base_and_reproduction_left_out(self):
        fork = pull(2, head={"ref": "x", "sha": "s", "repo": {"full_name": "someone/suite"}})
        gone = pull(3, head={"ref": "x", "sha": "s", "repo": None})
        repro = pull(4, head={"ref": "19.0-repro-9", "sha": "s", "repo": {"full_name": REPO}})
        github = FakeGitHub([pull(1, draft=True), fork, gone, repro, pull(5, base={"ref": "20.0"})])
        chosen, skipped = self.choose(github)
        self.assertIsNone(chosen)
        self.assertEqual(len(skipped), 5)

    def test_review_must_be_red_finished_and_quiet(self):
        for run in (
            review("success"),
            review("cancelled"),
            review(None, status="in_progress"),
            review(created="2026-12-24T21:30:00Z"),
        ):
            with self.subTest(run=run):
                self.assertIsNone(self.choose(FakeGitHub([pull(1)], run=run))[0])

    def test_no_review(self):
        self.assertIsNotNone(sheets.review_refusal(None, sheets.queue.parse_time(NIGHT), HOUR))

    def test_technical_failure_left_out(self):
        self.assertIsNone(self.choose(FakeGitHub([pull(1)], jobs=TECHNICAL))[0])

    def test_one_try_even_when_the_label_was_removed(self):
        self.assertIsNone(self.choose(FakeGitHub([pull(1)], events=[labelled(1, "2026-12-01T20:00:00Z")]))[0])
        self.assertEqual(self.choose(FakeGitHub([pull(1)], events=[labelled(1, name="argus-ok")]))[0], 1)

    def test_conflicts_leave_it_out_and_the_next_one_gets_the_turn(self):
        for mergeable, words in ((False, "conflicts with 19.0"), (None, "not said yet")):
            with self.subTest(mergeable=mergeable):
                github = FakeGitHub([pull(1), pull(2, created="2026-12-22T10:00:00Z")], conflicts={1: mergeable})
                chosen, skipped = self.choose(github)
                self.assertEqual(chosen, 2)
                self.assertIn(words, skipped[1])

    def test_mergeable_is_asked_again_while_github_computes_it(self):
        github = sheets.GitHub(REPO, "x")
        for answers, expected in (([None, None, False], False), ([True], True), ([None] * 4, None)):
            with self.subTest(answers=answers):
                left = list(answers)
                github.request = lambda path: {"mergeable": left.pop(0)}
                with mock.patch.object(sheets.queue.time, "sleep"):
                    self.assertIs(github.mergeable(1), expected)
                self.assertEqual(left, [])


class TestRun(unittest.TestCase):
    def run_main(self, github, *argv, now=NIGHT, **env):
        env = {"REPO": REPO, "GITHUB_TOKEN": "read", "LABEL_TOKEN": "app", "SHEET_LIMIT": "5", "NOW": now, **env}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            sheets, "GitHub", return_value=github
        ), redirect_stdout(out):
            self.assertEqual(sheets.main(list(argv)), 0)
        return out.getvalue()

    def test_labels_one_with_the_app_token(self):
        github = FakeGitHub([pull(1), pull(2)])
        self.run_main(github)
        self.assertEqual(github.labels, [(1, "app")])

    def test_dry_run_labels_nothing_at_any_hour(self):
        github = FakeGitHub([pull(1)])
        self.assertIn("#1", self.run_main(github, "--dry-run", now="2026-12-24T10:00:00Z", SHEET_LIMIT="0"))
        self.assertEqual(github.labels, [])

    def test_off_by_default(self):
        github = FakeGitHub([pull(1)])
        self.run_main(github, SHEET_LIMIT="0")
        self.assertEqual(github.labels, [])

    def test_only_inside_the_window_and_early_enough(self):
        for now in ("2026-12-24T17:59:00Z", "2026-12-25T01:01:00Z", "2026-12-25T03:00:00Z"):
            with self.subTest(now=now):
                github = FakeGitHub([pull(1)], run=review(created="2026-12-24T10:00:00Z"))
                self.run_main(github, now=now)
                self.assertEqual(github.labels, [])

    def test_night_limit_counts_only_zeus_tonight(self):
        full = [labelled(n) for n in range(10, 15)]
        github = FakeGitHub([pull(1)], tonight=full)
        self.run_main(github)
        self.assertEqual(github.labels, [])
        others = full[:4] + [labelled(20, actor="dhongu"), labelled(21, "2026-12-24T17:00:00Z")]
        github = FakeGitHub([pull(1)], tonight=others)
        self.run_main(github)
        self.assertEqual(len(github.labels), 1)

    def test_waits_while_mentor_writes(self):
        github = FakeGitHub([pull(1)], active=[{"id": 7}])
        self.run_main(github)
        self.assertEqual(github.labels, [])


class TestEventsSince(unittest.TestCase):
    def test_stops_at_the_first_older_event(self):
        github = sheets.GitHub(REPO, "t")
        events = [labelled(1, "2026-12-24T20:00:00Z"), labelled(2, "2026-12-24T10:00:00Z"), None]
        with mock.patch.object(github, "pages", return_value=iter(events)):
            found = github.events_since(sheets.queue.parse_time("2026-12-24T18:00:00Z"))
        self.assertEqual([e["issue"]["number"] for e in found], [1])


if __name__ == "__main__":
    unittest.main()

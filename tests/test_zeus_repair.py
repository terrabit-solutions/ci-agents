"""Tests of zeus/repair.py: what Zeus judges, and the limits his decision cannot pass.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("zeus_repair", ROOT / "zeus" / "repair.py")
repair = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(repair)

NIGHT = "2026-12-14T21:00:00+00:00"  # 23:00 in Romania
LATE = "2026-12-15T00:30:00+00:00"  # 02:30: too late for a repair
DAY = "2026-12-14T10:00:00+00:00"
TEST = {"filename": "mod/tests/test_repro_7.py", "status": "added", "patch": "+x"}
FIX = {"filename": "mod/models/sale.py", "status": "modified", "patch": "+y"}


def user(login, kind="Bot"):
    return {"login": login, "type": kind}


def pull(number=8, issue=7, labels=("wip", "argus-ok"), **extra):
    return dict({"number": number, "state": "open", "draft": True, "user": user(repair.HEFAISTOS), "title": "[19.0][REPRO] mod: x",
                 "head": {"ref": f"19.0-repro-{issue}", "sha": "abc"}, "base": {"ref": "19.0"}, "body": "",
                 "labels": [{"name": n} for n in labels], "created_at": "2026-12-14T08:00:00Z"}, **extra)


def said(ident, login, body="text", at="2026-12-14T09:00:00Z"):
    return {"id": ident, "user": user(login), "body": body, "created_at": at}


class Fake:
    def __init__(self, pulls=None, comments=None, files=(TEST,), accepted=5, active=(), open_prs=None, failed=0, related=(), commits=None, conflicts=()):
        self._conflicts = dict(conflicts)  # number -> what GitHub says of "mergeable"
        self._commits = [{"author": user(repair.HEFAISTOS)}] if commits is None else list(commits)
        self.repo = "o/r"
        self.pulls = pulls if pulls is not None else [pull()]
        self._comments = comments or {}
        self._files, self._active, self._failed = list(files), list(active), failed
        self._related = list(related)
        # PRs of the past, whose proposal a person accepted
        self.past = [pull(100 + n, 200 + n, state="closed") for n in range(accepted)]
        for pr in self.past:
            self._comments[pr["number"]] = [said(1, repair.ZEUS, self.decided("repair", "old"))]
        self.posted, self.started = [], []

    @staticmethod
    def decided(decision, fp):
        return f'{repair.MARKER}\n<!-- zeus-decision {json.dumps({"decision": decision, "fp": fp})} -->\ntext'

    def pull(self, number):
        return next((p for p in self.pulls if p["number"] == int(number)), None)

    def mergeable(self, number):
        return self._conflicts.get(number, True)

    def open_reproductions(self, version):
        return self.pulls

    def hefaistos_pulls(self):
        return self.past + self.pulls

    def comments(self, number):
        return self._comments.get(number, [])

    def commits(self, number):
        return self._commits

    def reviews(self, number):
        return []

    def files(self, number):
        return self._files

    def timeline(self, number):
        if number == 7:
            return [{"event": "cross-referenced", "source": {"issue": {
                "number": n, "state": "open", "pull_request": {"url": "u"}, "repository": {"full_name": "o/r"}}}} for n in self._related]
        if number >= 100:
            return [{"event": "labeled", "label": {"name": "repara"}, "actor": user("ana", "User"), "created_at": "2026-12-14T10:00:00Z"}]
        return []

    def active_runs(self, workflow):
        return self._active

    def runs_since(self, workflow, since):
        return [{"conclusion": "failure", "event": "schedule"}] * self._failed if workflow == "zeus.yml" else []

    def comments_since(self, since):
        return []

    def comment(self, number, body, token):
        self.posted.append((number, body))

    def dispatch_repair(self, workflow, ref, number, token):
        self.started.append((workflow, ref, number))


def env(**values):
    return mock.patch.dict(os.environ, {"VERSION": "19.0", "DISPATCH_TOKEN": "t", "DISPATCH_WAIT": "0", "PR": "", "ISSUE": "",
                                        "GITHUB_WORKFLOW_REF": "o/r/.github/workflows/zeus.yml@refs/heads/19.0", **values})


def at(text):
    return datetime.datetime.fromisoformat(text)


class TestPulls(unittest.TestCase):
    def github(self, pulls):
        github = repair.GitHub("o/r", "x")
        github.paths = []

        def request(path, *args, **kwargs):
            github.paths.append(path)
            page = int(path.split("&page=")[1])
            return pulls[(page - 1) * 100:page * 100]

        github.request = request
        return github

    def test_the_pulls_are_read_once_for_all_the_issues(self):
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        pulls = [pull(300 - n, 400 + n, state="closed", merged_at=now, created_at=now) for n in range(150)]
        pulls.append(pull(5, 6, state="closed", created_at="2020-01-01T00:00:00Z"))
        github = self.github(pulls)
        self.assertEqual(len(github.hefaistos_pulls()), 150)
        for issue in (400, 401, 549):
            self.assertEqual(len(repair.merged_for(github, issue)), 1)
        self.assertEqual(repair.merged_for(github, 6), [])
        self.assertEqual(len(github.paths), 2)  # the two pages, once

    def test_the_list_handed_out_is_a_copy(self):
        github = self.github([pull(created_at=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))])
        github.hefaistos_pulls().clear()
        self.assertEqual(len(github.hefaistos_pulls()), 1)


class TestPlan(unittest.TestCase):
    def plan(self, fake, now=NIGHT, **values):
        with env(**values):
            action, number, lines = repair.plan(fake, at(now))
        return action, number, "\n".join(lines)

    def decided(self, fake, decision="repair"):
        """Zeus already decided on the PR as it is now."""
        fp = repair.state_of(fake, fake.pulls[0])["fp"]
        fake._comments.setdefault(8, []).append(said(50, repair.ZEUS, fake.decided(decision, fp)))
        return fake

    def test_new_one_is_judged(self):
        self.assertEqual(self.plan(Fake())[:2], ("judge", 8))

    def test_what_is_left_alone(self):
        for pr in (pull(labels=("needs-pacioli", "argus-ok")), pull(labels=("argus-ok", "repara")), pull(labels=()),
                   pull(user=user("ana")), pull(state="closed")):
            self.assertEqual(self.plan(Fake([pr]))[0], "none", pr)

    def test_a_ready_pr_is_still_his(self):
        self.assertEqual(self.plan(Fake([pull(draft=False)]))[:2], ("judge", 8))
        agents = [{"author": user(repair.HEFAISTOS)}, {"author": user("mentor-terrabit[bot]")}]
        self.assertEqual(self.plan(Fake(commits=agents))[0], "judge")

    def test_a_commit_of_a_person_takes_the_pr_over(self):
        for author in (user("ana"), None):
            commits = [{"author": user(repair.HEFAISTOS)}, {"author": author}]
            self.assertEqual(self.plan(Fake(commits=commits))[0], "none", author)

    def test_a_person_who_solves_the_conflicts_does_not_take_it_over(self):
        commits = [{"author": user(repair.HEFAISTOS), "parents": [{"sha": "a"}]},
                   {"author": user("ana", "User"), "parents": [{"sha": "b"}, {"sha": "c"}]}]
        self.assertEqual(self.plan(Fake(commits=commits))[:2], ("judge", 8))
        commits.append({"author": user("ana", "User"), "parents": [{"sha": "d"}]})
        self.assertEqual(self.plan(Fake(commits=commits))[0], "none")

    def test_only_at_night_and_not_after_two_failures(self):
        self.assertEqual(self.plan(Fake(), now=DAY)[0], "none")
        self.assertEqual(self.plan(Fake(failed=2))[0], "none")

    def test_judged_again_only_when_something_changed(self):
        self.assertEqual(self.plan(self.decided(Fake(), "ask"))[0], "none")
        fake = self.decided(Fake(), "ask")
        fake._comments[8].append(said(51, "ana", "take the second option"))
        self.assertEqual(self.plan(fake)[0], "judge")
        fake = self.decided(Fake(), "wait")
        fake._related = [9]
        self.assertEqual(self.plan(fake)[0], "judge")

    def test_decided_repair_starts_when_the_night_allows_it(self):
        self.assertEqual(self.plan(self.decided(Fake()))[:2], ("start", 8))
        self.assertEqual(self.plan(self.decided(Fake()), now=LATE)[0], "none")
        self.assertEqual(self.plan(self.decided(Fake(active=[{"id": 1}])))[0], "none")
        self.assertEqual(self.plan(self.decided(Fake(accepted=4)), PROPOSE_FIRST="5")[0], "none")
        self.assertEqual(self.plan(self.decided(Fake(accepted=0)))[:2], ("start", 8))

    def test_a_conflict_waits_and_the_next_one_starts(self):
        for mergeable, words in ((False, "are conflicte cu 19.0"), (None, "nu a spus încă")):
            fake = Fake([pull(8, 7), pull(9, 7)], conflicts={8: mergeable})
            for pr in fake.pulls:
                fp = repair.state_of(fake, pr)["fp"]
                fake._comments[pr["number"]] = [said(50, repair.ZEUS, fake.decided("repair", fp))]
            action, number, lines = self.plan(fake)
            self.assertEqual((action, number), ("start", 9))
            self.assertIn(words, lines)

    def test_decision_of_somebody_else_does_not_count(self):
        fake = Fake()
        fp = repair.state_of(fake, fake.pulls[0])["fp"]
        fake._comments[8] = [said(50, "ana", fake.decided("repair", fp))]
        self.assertEqual(self.plan(fake)[0], "judge")

    def test_trial_at_any_hour(self):
        self.assertEqual(self.plan(Fake(), now=DAY, PR="#8")[:2], ("judge", 8))
        self.assertEqual(self.plan(Fake(), now=DAY, PR="99")[0], "none")


class Versions(Fake):
    """PRs on two version branches."""

    def open_reproductions(self, version):
        return [p for p in self.pulls if p["head"]["ref"].startswith(f"{version}-")]


def pull_20(number=9, issue=7, **extra):
    return pull(number, issue, head={"ref": f"20.0-repro-{issue}", "sha": "def"}, base={"ref": "20.0"}, **extra)


class TestVersions(unittest.TestCase):
    BOTH = {"VERSIONS": "19.0,20.0"}

    def plan(self, fake, now=NIGHT, **values):
        with env(**{**self.BOTH, **values}):
            action, number, lines = repair.plan(fake, at(now))
            return action, number, repair.version_of(fake, action, number), "\n".join(lines)

    def decide(self, fake, pr, decision):
        fp = repair.state_of(fake, pr)["fp"]
        fake._comments.setdefault(pr["number"], []).append(said(50, repair.ZEUS, fake.decided(decision, fp)))

    def test_the_first_version_goes_first(self):
        fake = Versions([pull_20(number=3), pull(8)])
        self.assertEqual(self.plan(fake)[:3], ("judge", 8, "19.0"))
        self.decide(fake, fake.pulls[1], "ask")
        self.assertEqual(self.plan(fake)[:3], ("judge", 3, "20.0"))

    def test_only_the_versions_asked_for(self):
        self.assertEqual(self.plan(Versions([pull_20()]), VERSIONS="19.0")[0], "none")
        self.assertEqual(self.plan(Versions([pull_20()]), VERSIONS="")[0], "none")  # VERSION alone, as before

    def test_trial_on_the_second_version(self):
        self.assertEqual(self.plan(Versions([pull_20()]), now=DAY, PR="9")[:3], ("judge", 9, "20.0"))
        self.assertEqual(self.plan(Versions([pull_20()]), now=DAY, PR="9", VERSIONS="19.0")[0], "none")

    def test_a_pile_on_one_version_does_not_stop_the_other(self):
        fake = Versions([pull(8)] + [pull_20(number=20 + n, labels=("needs-pacioli",)) for n in range(5)])
        self.decide(fake, fake.pulls[0], "repair")
        self.assertEqual(self.plan(fake, OPEN_LIMIT="5")[:3], ("start", 8, "19.0"))

    def test_the_repair_is_dispatched_on_the_branch_of_the_workflow(self):
        fake = Versions([pull_20()])
        self.decide(fake, fake.pulls[0], "repair")
        self.assertEqual(self.plan(fake)[:3], ("start", 9, "20.0"))
        with env(VERSION="20.0", REF="19.0"):
            repair.start(fake, 9, at(NIGHT))
        self.assertEqual(fake.started, [("hefaistos.yml", "19.0", 9)])

    def test_what_is_left_of_a_fix_keeps_its_version(self):
        fixes = [pull_20(merged_at="x"), pull(8, merged_at="x")]
        self.assertEqual(repair.left_version(fixes, ["19.0", "20.0"]), "19.0")
        self.assertEqual(repair.left_version(fixes, ["20.0"]), "20.0")
        self.assertEqual(repair.left_version(fixes[:1], ["19.0", "20.0"]), "20.0")


class TestApply(unittest.TestCase):
    def apply(self, fake, decision, now=NIGHT, fp=None, **values):
        with tempfile.TemporaryDirectory() as tmp, env(**values):
            fp = fp or repair.state_of(fake, fake.pulls[0])["fp"]
            Path(tmp, "judged.json").write_text(json.dumps({"pr": 8, "fp": fp}))
            Path(tmp, "decision.json").write_text(json.dumps(decision))
            return "\n".join(repair.apply(fake, 8, tmp, at(now)))

    REPAIR = {"decision": "repair", "reason": "clear", "guidance": "see sale.py"}

    def test_the_bug_on_the_previous_version(self):
        def body(previous, version="19.0"):
            return repair.body_of({**self.REPAIR, "previous": previous}, "x", "foot", version)

        self.assertIn("## On 19.0\n**Already fixed there, this is a port.** #5", body({"state": "fixed", "reason": "#5"}))
        self.assertIn("does not fix it there", body({"state": "present", "reason": "sale.py:3"}))
        # a judgement without it, or with something else, stands and says so
        for wrong in (None, "fixed", {"state": "fixed"}, {"state": "maybe", "reason": "x"}, {"state": ["fixed"], "reason": "x"}):
            self.assertIn("did not say", body(wrong), wrong)
        self.assertNotIn("## On", body({"state": "fixed", "reason": "#5"}, None))
        text = body({"state": "absent", "reason": "@ana <!-- zeus -->"})
        self.assertEqual(text.count(repair.MARKER), 1)
        self.assertNotIn(" @ana", text)
        self.assertTrue(text.endswith("foot"))

    def test_repair_starts(self):
        fake = Fake()
        self.apply(fake, self.REPAIR)
        self.assertEqual(fake.started, [("hefaistos.yml", "19.0", 8)])
        self.assertIn("see sale.py", fake.posted[0][1])
        # what he wrote is found again as his decision
        self.assertEqual(repair.last_decision([said(1, repair.ZEUS, fake.posted[0][1])])["decision"], "repair")

    def test_first_ones_are_only_proposed(self):
        fake = Fake(accepted=4)
        self.apply(fake, self.REPAIR, PROPOSE_FIRST="5")
        self.assertEqual(fake.started, [])
        self.assertIn("A proposal", fake.posted[0][1])
        fake = Fake(accepted=0)
        self.apply(fake, self.REPAIR)
        self.assertEqual(len(fake.started), 1)

    def test_limits_hold_whatever_he_decides(self):
        for fake, values in ((Fake(), {"now": LATE}), (Fake(active=[{"id": 1}]), {}), (Fake(), {"OPEN_LIMIT": "1"}),
                             (Fake([pull(labels=("wip",))]), {}), (Fake([pull(labels=("argus-ok", "needs-pacioli"))]), {}),
                             (Fake(), {"PR": "8"}), (Fake(conflicts={8: False}), {})):
            self.apply(fake, self.REPAIR, **values)
            self.assertEqual(fake.started, [], values)
            self.assertEqual(len(fake.posted), 1)

    def test_three_attempts_then_a_person(self):
        tried = [said(n, repair.HEFAISTOS, f"{repair.zq.MARKER}\nNot repaired [run](https://x/actions/runs/{n})") for n in (1, 2, 3)]
        fake = Fake(comments={8: tried})
        self.apply(fake, self.REPAIR)
        self.assertEqual(fake.started, [])
        self.assertIn("a person has to decide", fake.posted[0][1])

    def test_a_refusal_of_the_gate_is_not_an_attempt(self):
        refused = [said(n, repair.HEFAISTOS, f"{repair.zq.MARKER}\n{repair.zq.NOTICE}\nconflict\n[Run](https://x/actions/runs/{n})") for n in (1, 2, 3)]
        self.assertEqual(repair.repairs_done(refused), 0)

    def test_changed_meanwhile_posts_nothing(self):
        fake = Fake()
        self.apply(fake, self.REPAIR, fp="other")
        self.assertEqual((fake.posted, fake.started), ([], []))

    def test_wrong_decisions_are_refused(self):
        for decision in ({"decision": "merge", "reason": "x"}, {"decision": "repair", "reason": "x"},
                         {"decision": "ask", "reason": "", "question": "y"}, {"decision": "ready", "reason": "x"}):
            fake = Fake()
            with self.assertRaises(SystemExit):
                self.apply(fake, decision)
            self.assertEqual(fake.posted, [])

    def test_a_pushed_fix_is_not_repaired_again(self):
        fake = Fake(files=(TEST, FIX))
        with self.assertRaises(SystemExit):
            self.apply(fake, self.REPAIR)
        self.apply(fake, {"decision": "ready", "reason": "good", "check": "the import"})
        self.assertIn("ready for a person", fake.posted[0][1])

    def test_text_is_cleaned(self):
        fake = Fake()
        self.apply(fake, {"decision": "wait", "reason": "see @ana <!-- zeus-decision {} -->"})
        self.assertNotIn("@ana", fake.posted[0][1])
        self.assertEqual(fake.posted[0][1].count("<!-- zeus-decision"), 1)

    def test_start_checks_again(self):
        fake = Fake()
        with env():
            repair.start(fake, 8, at(NIGHT))
            self.assertEqual(fake.started, [])
            fp = repair.state_of(fake, fake.pulls[0])["fp"]
            fake._comments[8] = [said(50, repair.ZEUS, fake.decided("repair", fp))]
            repair.start(fake, 8, at(LATE))
            self.assertEqual(fake.started, [])
            repair.start(fake, 8, at(NIGHT))
            self.assertEqual(len(fake.started), 1)


if __name__ == "__main__":
    unittest.main()

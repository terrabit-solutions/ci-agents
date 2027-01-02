"""Tests of zeus/queue.py: which issue Zeus hands to Hefaistos, and when it hands none.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("zeus_queue", ROOT / "zeus" / "queue.py")
queue = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(queue)


def issue(number, title, labels=("bug", "19.0", "P2"), created="2026-10-16T10:00:00Z", **extra):
    data = {
        "number": number,
        "title": title,
        "labels": [{"name": name} for name in labels],
        "created_at": created,
        "state": "open",
        "comments": 0,
    }
    data.update(extra)
    return data


def numbers(issues):
    return [i["number"] for i in issues]


class TestChoice(unittest.TestCase):
    def choose(self, issues, tried=(), missing=(), limit=10):
        return queue.choose(
            issues,
            "19.0",
            tried=lambda i: i["number"] in tried,
            module_exists=lambda m: m not in missing,
            limit=limit,
        )

    def test_priority_then_oldest(self):
        issues = [
            issue(1, "[a] p3 old", ("bug", "19.0", "P3"), "2026-01-01T00:00:00Z"),
            issue(2, "[a] p2 new", ("bug", "19.0", "P2"), "2026-12-01T00:00:00Z"),
            issue(3, "[a] p1 newest", ("bug", "19.0", "P1"), "2026-12-10T00:00:00Z"),
            issue(4, "[a] p2 old", ("bug", "19.0", "P2"), "2026-10-01T00:00:00Z"),
            issue(5, "[a] none", ("bug", "19.0"), "2025-01-01T00:00:00Z"),
        ]
        chosen, _ = self.choose(issues)
        self.assertEqual(numbers(chosen), [3, 4, 2, 1, 5])

    def test_one_by_default(self):
        chosen, _ = self.choose([issue(1, "[a] x"), issue(2, "[a] y")], limit=1)
        self.assertEqual(numbers(chosen), [1])

    def test_refusals(self):
        issues = [
            issue(1, "[a] pr", pull_request={"url": "x"}),
            issue(2, "[a] closed", state="closed"),
            issue(3, "[a] no bug", ("19.0", "P1")),
            issue(4, "[a] other version", ("bug", "18.0", "P1")),
            issue(5, "[a] excluded", ("bug", "19.0", "P1", "no-repro")),
            issue(6, "the report of deltatech_x is wrong", ("bug", "19.0", "P1")),
            issue(7, "[a] tried", ("bug", "19.0", "P1")),
            issue(8, "[gone] missing module", ("bug", "19.0", "P1")),
            issue(9, "[a] good", ("bug", "19.0", "P3")),
        ]
        chosen, skipped = self.choose(issues, tried={7}, missing={"gone"})
        self.assertEqual(numbers(chosen), [9])
        reasons = {i["number"]: reason for i, reason in skipped}
        self.assertEqual(reasons[1], "a pull request")
        self.assertEqual(reasons[2], "closed")
        self.assertEqual(reasons[3], "no bug label")
        self.assertEqual(reasons[4], "no 19.0 label")
        self.assertEqual(reasons[5], "no-repro")
        self.assertEqual(reasons[6], "no [module] in the title")
        self.assertEqual(reasons[7], "already tried by Hefaistos")
        self.assertEqual(reasons[8], "no module gone on 19.0")

    def test_title_as_gate(self):
        self.assertEqual(queue.module_of("[deltatech_saga] x"), "deltatech_saga")
        self.assertEqual(queue.module_of("  TEST: [deltatech_saga] x"), "deltatech_saga")
        self.assertIsNone(queue.module_of("[Deltatech] x"))

    def test_lookups_stop_at_the_limit(self):
        seen = []

        def tried(i):
            seen.append(i["number"])
            return False

        queue.choose([issue(n, "[a] x") for n in range(1, 6)], "19.0", tried, lambda m: True, limit=2)
        self.assertEqual(seen, [1, 2])


class TestTitle(unittest.TestCase):
    def test_module_of(self):
        gate = (ROOT / "hefaistos" / "gate.py").read_text()
        for title, module in (
            ("[sale_x] text", "sale_x"), ("TEST [sale_x] text", "sale_x"), ("[19.0] sale_x: text", "sale_x"),
            ("sale_x: text", "sale_x"), ("[19.0] [sale_x] text", "sale_x"), ("[19.0][20.0] sale_x: text", "sale_x"), ("Error: text", None), ("[19.0] text", None),
            ("[19.0] sale_x / sale_y: text", None), ("note: text", None),
        ):
            self.assertEqual(queue.module_of(title), module, title)
        # the gate reads the title with the same expression
        self.assertIn(queue.TITLE.pattern, gate)


class TestVersions(unittest.TestCase):
    def test_stated(self):
        for title, body, versions in (
            ("[19.0] sale_x: a", "", ["19.0"]),
            ("[19.0][20.0] sale_x: a", "", ["19.0", "20.0"]),
            ("sale_x: a (19.0)", "", ["19.0"]),
            ("[20.0] sale_x: a (fix from 19.0 not ported)", "Also present on 19.0", ["20.0"]),
            ("[sale_x] a", "**Module:** `sale_x` (19.0 and 20.0). Found by the port to 20.0", ["19.0", "20.0"]),
            ("[sale_x] a", "**Modul:** `sale_x` (branch 19.0), `controllers/portal.py`.", ["19.0"]),
            ("[sale_x] a", "Present on both **19.0** and **20.0**.", ["19.0", "20.0"]),
            ("[sale_x] a", "so both 19.0 and 20.0 are affected", ["19.0", "20.0"]),
            ("[sale_x] a", "Problema există identic pe 19.0.", ["19.0"]),
        ):
            self.assertEqual(queue.stated_versions(issue(1, title, body=body)), versions, (title, body))

    def test_mentions_are_not_statements(self):
        for body in (
            "Found during the port of the 19.0 fixes to 20.0", "not present on 20.0", "Fixed in #3 (19.0)", None,
            "the .pot exists on 19.0 but not on 20.0", "Module: `sale_x`, see 19.0.1.2.3",
        ):
            self.assertEqual(queue.stated_versions(issue(1, "[sale_x] a", body=body)), [], body)

    def test_only_those_without_a_label(self):
        issues = [
            issue(1, "[19.0] sale_x: a", ("bug",)), issue(2, "[19.0] sale_x: a", ("bug", "20.0")),
            issue(3, "[19.0] sale_x: a", ("bug", "no-repro")), issue(4, "[19.0] a", ("bug",), pull_request={"url": "x"}),
            issue(5, "[sale_x] a", ("bug",)),
        ]
        github = mock.Mock()
        github.bugs.return_value = issues
        lines = "\n".join(queue.label_versions(github, "t"))
        github.add_labels.assert_called_once_with(1, ["19.0"], "t")
        self.assertIn("(1), de etichetat de un om: #5", lines)
        github.add_labels.reset_mock()
        queue.label_versions(github)
        github.add_labels.assert_not_called()


class TestFixes(unittest.TestCase):
    def test_handles(self):
        for text, expected in (
            ("Refs #12, #7", True), ("**Refs #7** - x", True), ("Fixes #7", True), ("Closes: #7", True),
            ("found while working on #7", False), ("Refs #77", False), ("Refs #1. See #7", False),
            ("Refs dhongu/other#7", False),
        ):
            self.assertIs(queue.handles({"title": "t", "body": text}, 7), expected, text)

    def test_order(self):
        issues = [issue(n, "[a] x", ("bug", "19.0", f"P{n}")) for n in (1, 2, 3)]
        fixes = {1: ([], [50]), 2: ([60], [])}
        run = lambda limit: queue.choose(issues, "19.0", lambda i: False, lambda m: True, limit=limit,
                                         fixes=lambda i: fixes.get(i["number"], ([], [])))
        chosen, skipped = run(5)
        self.assertEqual(numbers(chosen), [3, 1])
        self.assertEqual([(i["number"], r) for i, r in skipped], [(2, "handled by the open PR #60")])
        chosen, skipped = run(1)
        self.assertEqual(numbers(chosen), [3])
        self.assertIn((1, "maybe fixed by the merged PR #50, goes last"), [(i["number"], r) for i, r in skipped])

    def test_pulls_of_the_version(self):
        def event(number, state, merged, body, repo="o/r"):
            return {"event": "cross-referenced", "source": {"issue": {
                "number": number, "state": state, "title": "t", "body": body, "repository": {"full_name": repo},
                "pull_request": {"merged_at": merged}}}}
        github = queue.GitHub("o/r", "t")
        github.pages = lambda path, key=None: iter([
            event(1, "open", None, "Refs #9"), event(2, "closed", "2026", "Refs #9"), event(3, "closed", None, "Refs #9"),
            event(4, "open", None, "see #9"), event(5, "open", None, "Refs #9"), event(6, "open", None, "Refs #9", "o/s"),
        ])
        github.request = lambda path, **kw: {"base": {"ref": "20.0" if path.endswith("/5") else "19.0"}}
        self.assertEqual(github.fixes({"number": 9}, "19.0"), ([1], [2]))


class TestTried(unittest.TestCase):
    VERDICT = queue.MARKER + "\n**Not reproduced**"
    FAILURE = queue.MARKER + "\n" + queue.TECHNICAL + "\nHefaistos could not finish"

    def test_verdict_counts(self):
        self.assertTrue(queue.was_tried([self.VERDICT]))
        self.assertTrue(queue.was_tried([self.FAILURE, self.VERDICT]))

    def test_one_technical_failure_is_tried_again(self):
        self.assertFalse(queue.was_tried([]))
        self.assertFalse(queue.was_tried(["a person's comment"]))
        self.assertFalse(queue.was_tried([self.FAILURE]))

    def test_two_technical_failures_stop(self):
        self.assertTrue(queue.was_tried([self.FAILURE, self.FAILURE]))

    def test_a_refusal_is_not_a_try(self):
        for notice in (queue.NOTICE + "\nany text", "Hefaistos did not start: the title must begin with `[module]`",
                       "Hefaistos needs a version label (19.0, 18.0)", "Hefaistos reached today's limit of 10"):
            self.assertFalse(queue.was_tried([queue.MARKER + "\n" + notice]))
            self.assertTrue(queue.was_tried([queue.MARKER + "\n" + notice, self.VERDICT]))

    def test_the_marker_is_the_one_of_the_gate(self):
        gate = (ROOT / "hefaistos" / "gate.py").read_text()
        self.assertIn(f'NOTICE = "{queue.NOTICE}"', gate)
        self.assertIn("{MARKER}\\n{NOTICE}\\n", gate)


class TestWindow(unittest.TestCase):
    def at(self, text):
        import datetime
        return queue.window_start(datetime.datetime.fromisoformat(text), "20-05")

    def test_over_midnight(self):
        # winter: Romania is UTC+2
        self.assertEqual(self.at("2026-12-14T19:30:00+00:00").isoformat(), "2026-12-14T20:00:00+02:00")
        self.assertEqual(self.at("2026-12-15T01:00:00+00:00").isoformat(), "2026-12-14T20:00:00+02:00")
        self.assertIsNone(self.at("2026-12-15T03:30:00+00:00"))
        self.assertIsNone(self.at("2026-12-14T12:00:00+00:00"))


class FakeGitHub:
    def bugs(self):
        return []

    def fixes(self, issue, version):
        return [], []

    def __init__(self, issues=(), active=(), today=0, tried=(), runs=(), comments=(), waiting=0):
        self._comments = list(comments)
        self._waiting = [{"number": 100 + n} for n in range(waiting)]
        self._waiting_next = []
        self._runs = list(runs)
        self._issues = list(issues)
        self._active = list(active)
        self._today = today
        self._tried = set(tried)
        self.dispatched = []

    def issues(self, version):
        return [i for i in self._issues if version in {label["name"] for label in i["labels"]}]

    def tried(self, i):
        return i["number"] in self._tried

    def module_exists(self, module, version):
        return True

    def active_runs(self, workflow):
        return self._active

    def runs_today(self, workflow):
        return self._today

    def runs_since(self, workflow, since):
        return self._runs

    def comments_since(self, since):
        return self._comments

    def open_reproductions(self, version):
        return self._waiting if version == "19.0" else self._waiting_next

    def dispatch(self, workflow, ref, number, token):
        self.dispatched.append((workflow, ref, number, token))


class TestRun(unittest.TestCase):
    def run_queue(self, fake, *argv, now="2026-12-14T21:00:00+00:00"):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "REPO": "terrabit-solutions/bitshop",
                "GITHUB_TOKEN": "read",
                "DISPATCH_TOKEN": "write",
                "GITHUB_STEP_SUMMARY": os.path.join(tmp, "summary"),
                "GITHUB_OUTPUT": os.path.join(tmp, "output"),
                "NOW": now,
                "DISPATCH_WAIT": "0",
            }
            with mock.patch.dict(os.environ, env), mock.patch.object(queue, "GitHub", lambda repo, token: fake), \
                    mock.patch("sys.stdout"):
                queue.main(list(argv))
            read = lambda name: Path(env[name]).read_text() if Path(env[name]).exists() else ""
            return read("GITHUB_STEP_SUMMARY"), read("GITHUB_OUTPUT")

    def test_idle_dispatches_one(self):
        fake = FakeGitHub([issue(7, "[a] x", ("bug", "19.0", "P2")), issue(8, "[a] y", ("bug", "19.0", "P1"))], today=3)
        summary, output = self.run_queue(fake)
        self.assertEqual(fake.dispatched, [("hefaistos.yml", "19.0", 8, "write")])
        self.assertIn("issue=8", output)
        self.assertIn("#8 P1", summary)
        self.assertIn("3 din 30", summary)

    NEXT = {"VERSIONS": "19.0,20.0"}

    def test_the_next_version_when_the_first_has_none(self):
        issues = [issue(7, "[a] x", ("bug", "19.0", "P3")), issue(8, "[a] y", ("bug", "20.0", "P1"))]
        with mock.patch.dict(os.environ, self.NEXT):
            fake = FakeGitHub(issues)
            self.run_queue(fake)
            self.assertEqual(fake.dispatched[0][2], 7)
            fake = FakeGitHub(issues, tried={7})
            summary, _ = self.run_queue(fake)
        # 20.0 has no hefaistos.yml: the workflow is always dispatched on the first version
        self.assertEqual(fake.dispatched, [("hefaistos.yml", "19.0", 8, "write")])
        self.assertIn("există pe 20.0", summary)

    def test_both_labels_belong_to_the_first(self):
        fake = FakeGitHub([issue(7, "[a] x", ("bug", "19.0", "20.0"))])
        fake.module_exists = lambda module, version: version == "20.0"
        with mock.patch.dict(os.environ, self.NEXT):
            summary, _ = self.run_queue(fake)
        self.assertEqual(fake.dispatched, [])
        self.assertIn("in the queue of 19.0", summary)

    def test_open_limit_counts_all_versions(self):
        fake = FakeGitHub([issue(7, "[a] x")], waiting=20)
        fake._waiting_next = [{"number": 200 + n} for n in range(5)]
        with mock.patch.dict(os.environ, self.NEXT):
            summary, _ = self.run_queue(fake)
        self.assertEqual(fake.dispatched, [])
        self.assertIn("25 PR-uri", summary)

    def test_busy_does_nothing(self):
        fake = FakeGitHub([issue(7, "[a] x")], active=[{"id": 1, "html_url": "u"}])
        summary, output = self.run_queue(fake)
        self.assertEqual(fake.dispatched, [])
        self.assertIn("lucrează", summary)
        self.assertIn("issue=\n", output)

    def test_daily_limit_does_nothing(self):
        fake = FakeGitHub([issue(7, "[a] x")], today=30)
        summary, _ = self.run_queue(fake)
        self.assertEqual(fake.dispatched, [])
        self.assertIn("Plafonul", summary)

    def test_empty_queue(self):
        fake = FakeGitHub([issue(7, "[a] x")], tried={7})
        summary, _ = self.run_queue(fake)
        self.assertEqual(fake.dispatched, [])
        self.assertIn("goală", summary)

    def test_outside_the_window(self):
        fake = FakeGitHub([issue(7, "[a] x")])
        summary, _ = self.run_queue(fake, now="2026-12-14T10:00:00+00:00")
        self.assertEqual(fake.dispatched, [])
        self.assertIn("afara ferestrei", summary.replace("ă", "a"))

    def zeus_run(self, number, **extra):
        return dict({"id": number, "event": "workflow_dispatch", "status": "completed",
                     "triggering_actor": {"login": "github-actions[bot]"},
                     "created_at": f"2026-12-14T19:{number:02d}:00Z"}, **extra)

    def comment(self, run, number, technical=False):
        return {"body": queue.MARKER + "\n" + (queue.TECHNICAL if technical else "Not reproduced")
                + f"\n[run](https://github.com/o/r/actions/runs/{run})",
                "issue_url": f"https://api.github.com/repos/o/r/issues/{number}",
                "created_at": "2026-12-14T19:50:00Z"}

    def test_night_limit(self):
        person = self.zeus_run(40, triggering_actor={"login": "dhongu"})
        runs = [self.zeus_run(n) for n in range(10, 54)]
        comments = [self.comment(n, 1000 + n) for n in range(10, 55)]
        fake = FakeGitHub([issue(7, "[a] x")], runs=runs + [person], comments=comments)
        self.run_queue(fake)
        self.assertEqual(len(fake.dispatched), 1)
        fake = FakeGitHub([issue(7, "[a] x")], runs=runs + [self.zeus_run(54)], comments=comments)
        summary, _ = self.run_queue(fake)
        self.assertEqual(fake.dispatched, [])
        self.assertIn("Plafonul nopții", summary)

    def test_last_start(self):
        # 03:30 in Romania is 01:30 UTC in winter
        fake = FakeGitHub([issue(7, "[a] x")])
        self.run_queue(fake, now="2026-12-15T01:30:00+00:00")
        self.assertEqual(len(fake.dispatched), 1)
        fake = FakeGitHub([issue(7, "[a] x")])
        summary, _ = self.run_queue(fake, now="2026-12-15T01:31:00+00:00")
        self.assertEqual(fake.dispatched, [])
        self.assertIn("03:30", summary)

    def test_two_failures_in_a_row_stop_the_night(self):
        runs = [self.zeus_run(10), self.zeus_run(11), self.zeus_run(12)]
        # 11 said so in a comment, 12 left nothing at all
        fake = FakeGitHub([issue(7, "[a] x")], runs=runs,
                          comments=[self.comment(10, 1), self.comment(11, 2, technical=True)])
        summary, _ = self.run_queue(fake)
        self.assertEqual(fake.dispatched, [])
        self.assertIn("fără verdict", summary)

    def test_a_verdict_resets_the_failures(self):
        runs = [self.zeus_run(10), self.zeus_run(11), self.zeus_run(12)]
        fake = FakeGitHub([issue(7, "[a] x")], runs=runs,
                          comments=[self.comment(10, 1, technical=True), self.comment(11, 2),
                                    self.comment(12, 3, technical=True)])
        self.run_queue(fake)
        self.assertEqual(len(fake.dispatched), 1)

    def test_run_id_is_matched_whole(self):
        self.assertEqual(queue.failures_in_a_row([self.zeus_run(12)], [self.comment(123, 1)]), 1)

    def test_a_run_refused_by_the_gate_is_not_a_failure(self):
        runs = [self.zeus_run(10), self.zeus_run(11), self.zeus_run(12)]
        refused = [{**self.comment(n, 5), "body": self.comment(n, 5)["body"].replace(queue.MARKER, queue.MARKER + "\n" + queue.NOTICE)}
                   for n in (11, 12)]
        self.assertEqual(queue.failures_in_a_row(runs, refused + [self.comment(10, 1)]), 0)
        # nor does it hide the failures before it
        self.assertEqual(queue.failures_in_a_row(runs, refused), 1)

    def test_failed_tonight_waits_for_another_night(self):
        fake = FakeGitHub([issue(7, "[a] x"), issue(8, "[a] y")], runs=[self.zeus_run(10)],
                          comments=[self.comment(10, 7, technical=True)])
        summary, _ = self.run_queue(fake)
        self.assertEqual(fake.dispatched[0][2], 8)
        self.assertIn("another night", summary)

    def test_open_reproductions_stop(self):
        fake = FakeGitHub([issue(7, "[a] x")], waiting=24)
        self.run_queue(fake)
        self.assertEqual(len(fake.dispatched), 1)
        fake = FakeGitHub([issue(7, "[a] x")], waiting=25)
        summary, _ = self.run_queue(fake)
        self.assertEqual(fake.dispatched, [])
        self.assertIn("25 PR-uri", summary)

    def test_dry_run_starts_nothing(self):
        fake = FakeGitHub([issue(n, f"[a] {n}") for n in range(1, 8)], active=[{"id": 1, "html_url": "u"}])
        with mock.patch("builtins.print") as printed:
            self.run_queue(fake, "--dry-run", "--nights", "2", "--per-night", "3")
        self.assertEqual(fake.dispatched, [])
        text = printed.call_args[0][0]
        self.assertIn("Noaptea 2", text)
        self.assertIn("#6", text)
        self.assertNotIn("#7", text)


if __name__ == "__main__":
    unittest.main()

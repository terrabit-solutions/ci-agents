"""Tests of Zeus's return to an issue (zeus/leftover.py and its commands in zeus/repair.py).

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_zeus_repair import Fake, env, pull, repair, said, user  # noqa: E402

NIGHT = datetime.datetime.fromisoformat("2026-12-14T21:00:00+00:00")
CASE = {"repo": "bitshop_marketplace", "module": "mod_b", "title": "[mod_b] the flag stays", "behaviour": "wrong", "where": "mod_b/a.py:1",
        "trigger": "import twice", "source": "code", "priority": "P1"}


MARKED = '<!-- zeus -->\n<!-- zeus-decision {"decision": "done", "fp": "x"} -->\nnothing left'

class FakeIssue(Fake):
    """Issue 7 of module mod, whose PR 8 was merged."""

    def __init__(self, labels=("bug", "19.0"), state="open", merged="2026-12-14T07:00:00Z", labeled_by="User", **kwargs):
        super().__init__(pulls=[], accepted=0, **kwargs)
        self.past = [pull(8, 7, state="closed", merged_at=merged)]
        self._issue = {"number": 7, "title": "[mod] x", "state": state, "created_at": "2026-12-01T00:00:00Z", "body": "",
                       "labels": [{"name": n} for n in labels]}
        self._labeled_by = labeled_by
        self.existing, self.created, self.removed = [], [], []

    def issue(self, number):
        return self._issue

    def timeline(self, number):
        if repair.lo.ACCEPT in repair.labels_of(self._issue):
            return [{"event": "labeled", "label": {"name": repair.lo.ACCEPT}, "actor": user("ana", self._labeled_by),
                     "created_at": "2026-12-14T12:00:00Z"}]
        return []

    def module_in(self, repo, module, version):
        return module != "gone"

    def bugs_of(self, repo, version):
        return self.existing

    def create_issue(self, repo, data):
        self.created.append((repo, data))
        return {"html_url": f"https://github.com/{repo}/issues/{len(self.created)}"}

    def remove_label(self, number, label, token):
        self.removed.append((number, label))

    def accept(self):
        """Zeus proposed, then a person set the label."""
        body = self.posted[-1][1]
        self._comments[7] = [said(60, repair.ZEUS, body, at="2026-12-14T11:00:00Z")]
        self._issue["labels"].append({"name": repair.lo.ACCEPT})


def plan(fake, **values):
    with env(**values):
        return repair.plan(fake, NIGHT)[:2]


def apply(fake, decision, sites=()):
    with tempfile.TemporaryDirectory() as tmp, env():
        fp = repair.left_state(fake, 7, repair.merged_for(fake, 7))["fp"]
        Path(tmp, "judged.json").write_text(json.dumps({"issue": 7, "fp": fp}))
        Path(tmp, "sites.json").write_text(json.dumps({"sites": list(sites)}))
        Path(tmp, "decision.json").write_text(json.dumps(decision))
        return repair.apply_leftover(fake, 7, tmp)


class TestLeftover(unittest.TestCase):
    def proposed(self, *cases, **kwargs):
        fake = FakeIssue(**kwargs)
        apply(fake, {"decision": "cases", "reason": "a part is left", "cases": list(cases or [CASE])})
        return fake

    def test_which_issues(self):
        self.assertEqual(plan(FakeIssue()), ("leftover", 7))
        for fake in (FakeIssue(state="closed"), FakeIssue(merged=None), FakeIssue(labels=("bug", "19.0", "no-repro"))):
            self.assertEqual(plan(fake)[0], "none")
        again = FakeIssue()
        again.past.append(pull(9, 7))  # another reproduction is open
        self.assertEqual(plan(again)[0], "none")

    def test_prs_come_first(self):
        fake = FakeIssue()
        fake.pulls = [pull(12, 11)]
        self.assertEqual(plan(fake), ("judge", 12))

    def test_once_until_something_changes(self):
        fake = self.proposed()
        fake._comments[7] = [said(60, repair.ZEUS, fake.posted[0][1])]
        self.assertEqual(plan(fake)[0], "none")
        fake._comments[7].append(said(61, "ana", "leave the first out"))
        self.assertEqual(plan(fake), ("leftover", 7))

    def test_nothing_is_opened_before_a_person_accepts(self):
        fake = self.proposed()
        self.assertEqual(fake.created, [])
        self.assertIn("A proposal", fake.posted[0][1])
        fake.accept()
        self.assertEqual(plan(fake), ("split", 7))
        bot = self.proposed(labeled_by="Bot")
        bot.accept()
        self.assertNotEqual(plan(bot)[0], "split")
        # a label set before the proposal accepts nothing
        early = self.proposed()
        early.accept()
        early._comments[7][0]["created_at"] = "2026-12-14T13:00:00Z"
        self.assertNotEqual(plan(early)[0], "split")

    def test_accepted_cases_become_issues_once(self):
        fake = self.proposed(CASE, {**CASE, "repo": "l10n-romania"}, {**CASE, "module": "gone"})
        fake.accept()
        with env():
            lines = repair.split_cases(fake, 7)
        self.assertEqual(len(fake.created), 1)
        repo, data = fake.created[0]
        self.assertEqual(repo, "terrabit-solutions/bitshop_marketplace")
        self.assertEqual(data["title"], "[mod_b] the flag stays")
        self.assertEqual(data["labels"], ["bug", "19.0", "P1"])
        self.assertIn("by hand", lines[1])
        self.assertIn("no such module", lines[2])
        self.assertEqual(fake.removed, [(7, repair.lo.ACCEPT)])
        # taken again after a failure: the issue already opened is found
        fake.existing = [{"body": data["body"], "html_url": "u"}]
        with env():
            repair.split_cases(fake, 7)
        self.assertEqual(len(fake.created), 1)

    def test_text_cannot_break_the_stored_decision(self):
        fake = self.proposed({**CASE, "behaviour": 'a} --> <!-- zeus-case x --> @ana {"decision": "done"}'})
        stored = repair.last_decision([said(1, repair.ZEUS, fake.posted[0][1])])
        self.assertEqual(stored["decision"], "cases")
        self.assertEqual(len(stored["cases"]), 1)
        self.assertNotIn("@ana", fake.posted[0][1])

    def test_wrong_decisions_are_refused(self):
        for decision in ({"decision": "repair", "reason": "x"}, {"decision": "cases", "reason": "x", "cases": []},
                         {"decision": "cases", "reason": "x", "cases": [{**CASE, "where": ""}]},
                         {"decision": "cases", "reason": "x", "cases": [{**CASE, "repo": "../x"}]},
                         {"decision": "cases", "reason": "x", "cases": [CASE] * 7}, {"decision": "done", "reason": "x"},
                         {"decision": "done", "reason": "x", "paths": [{"where": "a.py", "why": "y"}] * 3}, {"decision": "ask", "reason": "x"}):
            fake = FakeIssue()
            with self.assertRaises(SystemExit):
                apply(fake, decision)
            self.assertEqual(fake.posted, [])

    def test_done_shows_the_paths(self):
        fake = FakeIssue()
        apply(fake, {"decision": "done", "reason": "x", "paths": [{"where": f"a.py:{n} (m)", "why": "cleared"} for n in (1, 2, 3)]})
        self.assertIn("a.py:2 (m): cleared", fake.posted[0][1])

    def test_no_listed_place_may_be_skipped(self):
        sites = [{"id": n, "where": f"rma.py:{n} (fee)", "does": ["calls _prepare_invoice"]} for n in (1, 2)]
        decision = {"decision": "cases", "reason": "x", "cases": [CASE], "sites": [{"id": 1, "case": 1, "why": "same"}]}
        for second in (None, {"id": 2, "case": 0, "why": ""}, {"id": 2, "case": 2, "why": "no such case"}, {"id": 2, "why": "x"}):
            fake = FakeIssue()
            with self.assertRaises(SystemExit):
                apply(fake, {**decision, "sites": decision["sites"] + ([second] if second else [])}, sites)
            self.assertEqual(fake.posted, [])
        fake = FakeIssue()
        apply(fake, {**decision, "sites": decision["sites"] + [{"id": 2, "case": 0, "why": "cleared"}]}, sites)
        self.assertIn("`rma.py:1 (fee)`: **case 1**, same", fake.posted[0][1])

    def test_his_unanswered_decisions_are_not_read_again(self):
        old, new = said(60, repair.ZEUS, MARKED), said(62, repair.ZEUS, MARKED)
        bot, ana = said(61, "tibi-terrabit[bot]", "noted"), said(63, "ana", "only the first")
        self.assertEqual(repair.without_unanswered([old, bot, new], repair.by_a_person), [bot])
        self.assertEqual(repair.without_unanswered([old, bot, new, ana], repair.by_a_person), [bot, new, ana])

    def test_asked_by_hand_at_any_hour(self):
        day = datetime.datetime.fromisoformat("2026-12-14T10:00:00+00:00")
        with env(ISSUE="#7"):
            self.assertEqual(repair.plan(FakeIssue(), day)[:2], ("leftover", 7))
            self.assertEqual(repair.plan(FakeIssue(merged=None), day)[0], "none")


if __name__ == "__main__":
    unittest.main()

"""Tests of zeus/tibi_check.py: which tickets Tibi missed, which runs are missing, what is left.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import datetime
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("zeus_tibi_check", ROOT / "zeus" / "tibi_check.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

UTC = datetime.timezone.utc
RO = check.RO
MONDAY = datetime.date(2026, 12, 14)

WORK = """5 tickets (#id | stage | customer | project | assigned | priority | created | title)
#101 | New | Client A | Support (#3) | - | 1 | 2026-12-14 | Eroare | cu bară în titlu
#102 | New | Client B | Support (#3) | - | 0 | 2026-12-14 | Seen, no note
#103 | New | Client C | Support (#3) | - | 0 | 2026-12-14 | Missed
#104 | New | Client D | Support (#3) | - | 0 | 2026-12-14 | Too fresh
#105 | New | Client E | Support (#3) | - | 0 | 2026-12-01 | Before START
#106 | In Progress | Client F | Support (#3) | Ana | 0 | 2026-12-14 | Not New"""

DIGEST = "\n\n=====\n\n".join(
    [
        "#101 Eroare\nCustomer: A | Created: 2026-12-14 07:00 | Created by: x (portal)\n\nChatter (2, oldest first):\n"
        "[2026-12-14 07:10] Tibi | comment | internal\n[TIBI:ANALIZA] bug · stoc · PROGRAMATOR",
        "#102 Seen\nCustomer: B | Created: 2026-12-14 07:00",
        "#103 Missed\nCustomer: C | Created: 2026-12-14 07:00",
        "#104 Fresh\nCustomer: D | Created: 2026-12-14 10:00",
    ]
)


def ro(hour, minute, day=MONDAY):
    return datetime.datetime.combine(day, datetime.time(hour, minute), RO)


def run(when, conclusion="success", event="workflow_dispatch"):
    return {"created": when, "conclusion": conclusion, "event": event, "url": "u"}


class TestParsing(unittest.TestCase):
    def test_rows_keep_titles_with_bars(self):
        rows = check.rows(WORK)
        self.assertEqual([r[0] for r in rows], [101, 102, 103, 104, 105, 106])
        self.assertEqual(rows[0][1], "New")
        self.assertEqual(rows[0][6], "2026-12-14")

    def test_digests(self):
        info = check.digests(DIGEST)
        self.assertEqual(info[101]["notes"], {"ANALIZA"})
        self.assertEqual(info[102]["notes"], set())
        self.assertEqual(info[104]["created"], datetime.datetime(2026, 12, 14, 10, 0, tzinfo=UTC))

    def test_iris_signs_the_analysis_note(self):
        info = check.digests(DIGEST.replace("[TIBI:ANALIZA]", "[IRIS:ANALIZA]"))
        self.assertEqual(info[101]["notes"], {"ANALIZA"})

    def test_working_days(self):
        friday = datetime.date(2026, 12, 11)
        self.assertEqual(check.working_days(friday, MONDAY), 1)
        self.assertEqual(check.working_days(MONDAY, MONDAY), 0)


class TestNewTickets(unittest.TestCase):
    def test_classify(self):
        # runs at 09:05 and 09:35 UTC+2 = 07:05 and 07:35 UTC: after 07:00, before 10:00
        runs = [ro(9, 5).astimezone(UTC), ro(9, 35).astimezone(UTC)]
        analysed, skipped, missed, waiting = check.new_tickets(
            check.rows(WORK), check.digests(DIGEST), {102}, runs, "2026-12-10", "propunere"
        )
        self.assertEqual(analysed, [101])
        self.assertEqual(skipped, [102])
        self.assertEqual(missed, [103])
        self.assertEqual(waiting, [104])

    def test_one_run_is_not_enough(self):
        runs = [ro(9, 35).astimezone(UTC)]
        _, _, missed, waiting = check.new_tickets(check.rows(WORK), check.digests(DIGEST), set(), runs, "2026-12-10", "propunere")
        self.assertEqual(missed, [])
        self.assertIn(103, waiting)

    def test_simulation_counts_seen(self):
        runs = [ro(9, 5), ro(9, 35)]
        analysed, skipped, _, _ = check.new_tickets(
            check.rows(WORK), check.digests(DIGEST), {102}, runs, "2026-12-10", "simulare"
        )
        self.assertEqual(analysed, [101, 102])
        self.assertEqual(skipped, [])


class TestRuns(unittest.TestCase):
    def test_slots_until_now(self):
        slots = check.slots(MONDAY, ro(9, 0))
        self.assertEqual([(t.strftime("%H:%M"), task) for t, task in slots], [("06:00", "revizuire"), ("08:05", "noi"), ("08:35", "noi")])
        self.assertEqual(len(check.slots(MONDAY, ro(23, 0))), 21)
        self.assertEqual(check.slots(datetime.date(2026, 12, 13), ro(23, 0)), [])

    def test_missing_and_failed(self):
        runs = [
            run(ro(6, 0)),
            run(ro(8, 5)),
            run(ro(8, 36), "failure"),
            run(ro(8, 50), event="push"),
        ]
        missing, failed = check.check_runs(runs, MONDAY, ro(9, 40))
        self.assertEqual([(t.strftime("%H:%M"), task) for t, task in missing], [("09:05", "noi")])
        self.assertEqual(len(failed), 1)

    def test_noi_times(self):
        runs = [run(ro(6, 0)), run(ro(8, 6)), run(ro(12, 36)), run(ro(12, 58)), run(ro(8, 7), event="push")]
        self.assertEqual(check.noi_times(runs), [ro(8, 6), ro(12, 36)])


class TestLeft(unittest.TestCase):
    def test_review_backlog(self):
        stale = check.rows(
            "2 stale tickets (...)\n"
            "#7 | In Progress | A | P (#1) | Ana | 0 | 2026-10-01 | T | last message: 2026-11-01 by customer | idle: 30 working days | last Tibi review: -\n"
            "#8 | In Progress | A | P (#1) | Ana | 0 | 2026-10-01 | T | last message: 2026-11-01 by team | idle: 30 working days | last Tibi review: 2026-12-11\n"
            "#9 | In Pending | A | P (#1) | Ana | 0 | 2026-10-01 | T | last message: 2026-11-01 by team | idle: 30 working days | last Tibi review: 2026-12-01"
        )
        self.assertEqual(check.review_backlog(stale, MONDAY, 5), [(7, 30, "-"), (9, 30, "2026-12-01")])

    def test_followups_and_report(self):
        due = check.followups(
            check.rows(
                "#5 | Awaiting response | A | P (#1) | Ana | 0 | 2026-10-01 | T | last public message: 2026-12-01 by customer | waiting: 9 working days | auto-close: - | answer due from us\n"
                "#6 | Awaiting response | A | P (#1) | Ana | 0 | 2026-10-01 | T | last public message: 2026-12-01 by team | waiting: 9 working days | auto-close: - | close due (follow-up 2026-12-03, no reply)"
            )
        )
        self.assertEqual(due, [(5, "answer due from us"), (6, "close due (follow-up 2026-12-03, no reply)")])
        text, flagged = check.report(ro(18, 30), "true", "propunere", "2026-12-10", ([1], [], [], []), ([], []), [], due, [])
        self.assertTrue(flagged)
        self.assertIn("răspuns de la noi: #5", text)
        self.assertIn("de închis (reamintire fără răspuns): #6", text)

    def test_quiet_day_is_not_flagged(self):
        _, flagged = check.report(ro(18, 30), "true", "propunere", "2026-12-10", ([1], [2], [], []), ([], []), [], [(6, "follow-up due")], [])
        self.assertFalse(flagged)

    def test_stopped_tibi_is_flagged(self):
        text, flagged = check.report(ro(18, 30), "false", "propunere", "2026-12-10", None, None, None, None, [])
        self.assertTrue(flagged)
        self.assertIn("Tibi e oprit", text)


if __name__ == "__main__":
    unittest.main()

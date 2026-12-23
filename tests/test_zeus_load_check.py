"""Tests of zeus/load_check.py: the load of each colleague and of each agent.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import datetime
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "zeus"))
SPEC = importlib.util.spec_from_file_location("zeus_load_check", ROOT / "zeus" / "load_check.py")
load = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(load)

NOW = datetime.datetime(2026, 12, 23, 16, 30, tzinfo=datetime.timezone.utc)
ANA, DAN = [{"id": 7, "name": "Ana"}], [{"id": 9, "name": "Dan"}]


def run(name, conclusion="success", start="2026-12-22T10:00:00Z", end="2026-12-22T10:30:00Z", status="completed"):
    return {"name": name, "conclusion": conclusion, "status": status, "run_started_at": start, "updated_at": end}


class TestPeople(unittest.TestCase):
    def test_totals_are_by_user_id_and_keep_the_names(self):
        names = {}
        found = load.totals([{"user_id": ANA, "__count": 3}, {"user_id": [], "__count": 2}, {"user_id": [9, "Dan"], "__count": 1}], "user_id", names=names)
        self.assertEqual(found, {7: 3, 0: 2, 9: 1})
        self.assertEqual(names[7], "Ana")
        self.assertEqual(names[9], "Dan")

    def test_rows_the_most_loaded_first_without_the_idle_and_the_unassigned(self):
        names = {7: "Ana", 9: "Dan", 11: "Ion", 0: load.NOBODY}
        rows = load.people(names, {7: 2, 0: 5}, {9: 6, 7: 1}, {7: 12.26, 11: 0}, {9: 1}, {9: 2})
        self.assertEqual(rows, [("Dan", 0, 6, 2, 1, 0), ("Ana", 2, 1, 0, 0, 12.3)])


class TestMonth(unittest.TestCase):
    TODAY = datetime.date(2026, 12, 23)  # 23 working days in the month, 17 up to today

    def test_available_hours_less_time_off_against_the_timesheets(self):
        names = {7: "Ana", 9: "Dan"}
        rows = load.month(names, self.TODAY, {7: (16, 2), 9: (10, 2)}, {7: 40, 9: 10}, {7: 24}, {7: 56, 9: 85}, {7: 30}, {7: 12.5})
        # Ana: 8 h a day: 184 - 40 = 144 in the month, 136 - 24 = 112 so far, 56 worked = 50 %
        # Dan: 5 h a day (his holiday lines): 115 - 10 = 105, 85 so far, 85 worked = 100 %
        self.assertEqual(rows, [("Dan", 105, 85, 85, 100, 0, 0), ("Ana", 144, 112, 56, 50, 30, 12.5)])

    def test_without_a_holiday_line_the_day_is_the_default_one(self):
        rows = load.month({7: "Ana"}, self.TODAY, {}, {}, {}, {7: 68}, {}, {}, 4.0)
        self.assertEqual(rows, [("Ana", 92, 68, 68, 100, 0, 0)])

    def test_the_task_with_nobody_is_left_out(self):
        self.assertEqual(load.month({}, self.TODAY, {}, {}, {}, {}, {0: 40}, {}), [])


class TestAgents(unittest.TestCase):
    def test_the_register(self):
        recent = [{"to_agent": "iris", "state": "done", "__count": 3, "duration:avg": 2.0},
                  {"to_agent": "iris", "state": "todo", "__count": 1, "duration:avg": False},
                  {"to_agent": "tibi", "state": "done", "__count": 2, "duration:avg": False}]
        rows = load.register(recent, [{"to_agent": "iris", "__count": 1}, {"to_agent": "user", "__count": 4}])
        self.assertEqual(rows, [("iris", 4, 3, 1, 2.0), ("tibi", 2, 2, 0, None), ("user", 0, 0, 4, None)])

    def test_the_runs_by_workflow(self):
        runs = [run("tibi"), run("tibi", "failure", end="2026-12-22T10:10:00Z"), run("zeus-tibi", end="2026-12-22T10:02:00Z"),
                run("tibi", None, status="in_progress")]
        self.assertEqual(load.workflows(runs), [("tibi", 3, 1, 40), ("zeus-tibi", 1, 0, 2)])


class TestSection(unittest.TestCase):
    def test_the_tables(self):
        lines = load.section([("Ana", 2, 1, 0, 0, 12.5)], [("iris", 4, 3, 1, 2.0), ("tibi", 2, 2, 0, None)], [("o/r", [("tibi", 3, 1, 40)])], 7)
        self.assertIn("| Ana | 2 | 1 | 0 | 0 | 12,5 |", lines)
        self.assertIn("| iris | 4 | 3 | 1 | 2 |", lines)
        self.assertIn("| către colegi | 1 | 0 | 1 | - |", load.section(None, [("user", 1, 0, 1, None)], [], 7))
        self.assertIn("| tibi | 2 | 2 | 0 | - |", lines)
        self.assertIn("| Rulări în `o/r` | Rulări | Eșuate | Minute |", lines)
        self.assertTrue(lines[-1].startswith("| tibi | 3 | 1 | 40"))

    def test_what_could_not_be_read_is_said(self):
        lines = load.section(None, None, [], 7, ["orele pontate: refuzat"])
        self.assertEqual(lines[-1], "- nu s-a putut citi: orele pontate: refuzat")
        self.assertFalse(any(line.startswith("| Coleg") for line in lines))


class TestCollect(unittest.TestCase):
    def collect(self, fail=(), runs_error=None):
        calls = []

        def call(tool, **arguments):
            calls.append((tool, arguments))
            key = (arguments["model"], arguments["groupby"][0])
            if key in fail:
                raise RuntimeError("The model is not available\nmore")
            if arguments["model"] == "account.analytic.line" and arguments["domain"][0] == ["date", ">=", "2026-12-01"]:
                off = "|" in arguments["domain"] or ["global_leave_id", "!=", False] in arguments["domain"]
                return [{"user_id": ANA, "unit_amount:sum": 16 if off else 60, "__count": 2}]
            if key == ("helpdesk.ticket", "team_id"):
                return [{"team_id": [1, "T"], "__count": 1}]
            if key == ("helpdesk.ticket", "user_id") and "allocated_hours:sum" in arguments["aggregates"]:
                return [{"user_id": ANA, "allocated_hours:sum": 3, "remaining_hours:sum": -1.5, "__count": 2},
                        {"user_id": DAN, "allocated_hours:sum": 2, "remaining_hours:sum": 2, "__count": 1}]
            if key == ("project.task", "project_id"):
                return [{"project_id": [5, "P"], "__count": 1 if ["allocated_hours", ">", 0] in arguments["domain"] else 6}]
            if key == ("project.task", "user_ids") and "allocated_hours:sum" in arguments["aggregates"]:
                return [{"user_ids": DAN, "allocated_hours:sum": 10, "remaining_hours:sum": 4, "__count": 6}]
            return {("helpdesk.ticket", "user_id"): [{"user_id": ANA, "__count": 2}],
                    ("project.task", "user_ids"): [{"user_ids": DAN, "__count": 6}],
                    ("account.analytic.line", "user_id"): [{"user_id": ANA, "unit_amount:sum": 12.5}],
                    ("terrabit.zeus.handoff", "to_user_id"): [{"to_user_id": DAN, "__count": 1}],
                    ("terrabit.zeus.handoff", "to_agent"): [{"to_agent": "iris", "state": "done", "__count": 3, "duration:avg": 1.5}]}[key]

        def runs_of(repo, since, token):
            if runs_error:
                raise runs_error
            self.since = since
            return [run("tibi")]

        with mock.patch.dict(os.environ, {"REPO": "o/tibi", "GITHUB_TOKEN": "t"}):
            return load.collect(NOW, {9: 2}, call, runs_of), calls

    def test_reads_grouped_and_only_reads(self):
        lines, calls = self.collect()
        self.assertEqual({tool for tool, _ in calls}, {"aggregate"})
        self.assertEqual(len(calls), 15)
        self.assertIn("| Ana | 168 | 120 | 60 | 50 % | 3 | -1,5 |", lines)
        self.assertIn("| Dan | 184 | 136 | 0 | 0 % | 12 | 6 |", lines)
        self.assertIn("Taskuri deschise cu ore estimate: 1 din 6. Tichete deschise cu ore estimate: 1 din 2.", lines)
        self.assertIn("| Dan | 0 | 6 | 2 | 1 | 0 |", lines)
        self.assertIn("| Ana | 2 | 0 | 0 | 0 | 12,5 |", lines)
        self.assertIn("| tibi | 1 | 0 | 30 |", lines)
        self.assertEqual(self.since, datetime.date(2026, 12, 17))

    def test_the_hours_stop_today_and_leave_out_time_off(self):
        _, calls = self.collect()
        domain = next(a["domain"] for _, a in calls if a["model"] == "account.analytic.line" and ["date", ">=", "2026-12-17"] in a["domain"])
        self.assertIn(["date", "<=", "2026-12-23"], domain)
        self.assertIn(["date", ">=", "2026-12-17"], domain)
        self.assertIn(["holiday_id", "=", False], domain)

    def test_a_server_without_the_ticket_estimate_keeps_the_tasks(self):
        lines, _ = self.collect(fail={("helpdesk.ticket", "team_id")})
        self.assertIn("Taskuri deschise cu ore estimate: 1 din 6.", lines)
        self.assertIn("- nu s-a putut citi: tichetele cu estimare: The model is not available", lines)

    def test_a_reading_that_fails_is_named_and_the_rest_stays(self):
        lines, _ = self.collect(fail={("account.analytic.line", "user_id")}, runs_error=OSError("HTTP 403"))
        self.assertIn("| Ana | 2 | 0 | 0 | 0 | 0 |", lines)
        self.assertIn("- nu s-a putut citi: orele pontate: The model is not available", lines)
        self.assertFalse(any(line.startswith("| Luna") for line in lines))
        self.assertIn("- nu s-a putut citi: rulările din `o/tibi`: HTTP 403", lines)


class TestReport(unittest.TestCase):
    def test_the_section_is_in_the_report_and_never_flags(self):
        spec = importlib.util.spec_from_file_location("zeus_tibi_check_load", ROOT / "zeus" / "tibi_check.py")
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        text, flagged = check.report(NOW, "true", "propunere", "2026-12-19", None, None, None, None, [], None, ["| x |"])
        self.assertIn("**5. Încărcarea**\n| x |", text)
        self.assertFalse(flagged)


if __name__ == "__main__":
    unittest.main()

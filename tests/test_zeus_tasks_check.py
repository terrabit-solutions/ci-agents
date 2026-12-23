"""Tests of zeus/tasks_check.py: which open project tasks Zeus flags.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import os
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("zeus_tasks_check", ROOT / "zeus" / "tasks_check.py")
tasks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tasks)

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 23, 16, 30, tzinfo=UTC)  # a Wednesday
TEAM = {"TERRABIT SOLUTIONS SRL, Ana"}
USERS = [{"id": 1, "partner_id": [10, "TERRABIT SOLUTIONS SRL, Ana"]}, {"id": 2, "partner_id": False}]


def task(ident, stage="În desfășurare", users=(1,), partner=True, moved="2026-12-22 08:00:00", deadline=False, name="Task"):
    return {"id": ident, "name": f"{name} {ident}", "project_id": [5, "Client SRL"], "stage_id": [9, stage], "user_ids": list(users),
            "partner_id": [7, "Client SRL"] if partner else False, "date_last_stage_update": moved, "date_deadline": deadline}


def said(author, date, subtype="Discussions", visibility="public"):
    return {"author": author, "date": date, "subtype": subtype, "visibility": visibility, "type": "comment"}


class TestWaiting(unittest.TestCase):
    def test_the_customer_wrote_last(self):
        chat = [said("TERRABIT SOLUTIONS SRL, Ana", "2026-12-22 10:00:00", "Note", "internal"),
                said("Client SRL, Dan", "2026-12-18 09:00:00"), said("TERRABIT SOLUTIONS SRL, Ana", "2026-12-17 09:00:00")]
        self.assertEqual(tasks.waiting_since(chat, TEAM), datetime.datetime(2026, 12, 18, 9, 0, tzinfo=UTC))

    def test_the_team_answered_or_nobody_wrote(self):
        answered = [said("TERRABIT SOLUTIONS SRL, Ana", "2026-12-19 09:00:00"), said("Client SRL, Dan", "2026-12-18 09:00:00")]
        self.assertIsNone(tasks.waiting_since(answered, TEAM))
        self.assertIsNone(tasks.waiting_since([said("Client SRL, Dan", "2026-12-18 09:00:00", "Stage Changed")], TEAM))
        self.assertIsNone(tasks.waiting_since([], TEAM))

    def test_team_names_come_from_the_contacts(self):
        self.assertEqual(tasks.team_names(USERS), TEAM)


class TestLists(unittest.TestCase):
    def found(self, items, chats=None, **options):
        return {key: [(t["id"], days) for t, days in rows] for key, rows in tasks.lists(items, chats or {}, TEAM, NOW, **options).items()}

    def test_a_clean_task_is_in_no_list(self):
        found = self.found([task(1)], {1: [said("TERRABIT SOLUTIONS SRL, Ana", "2026-12-22 09:00:00")]})
        self.assertEqual(found, {"unassigned": [], "waiting": [], "idle": [], "overdue": []})

    def test_unassigned_has_the_age_of_its_stage(self):
        self.assertEqual(self.found([task(1, users=())])["unassigned"], [(1, 1)])
        self.assertEqual(self.found([task(2, users=(), moved=False)])["unassigned"], [(2, 0)])

    def test_waiting_counts_working_days_and_sorts_the_longest_first(self):
        chats = {1: [said("Client SRL, Dan", "2026-12-21 09:00:00")],  # Monday: 2 working days
                 2: [said("Client SRL, Dan", "2026-12-22 09:00:00")],  # Tuesday: 1, not yet
                 3: [said("Client SRL, Dan", "2026-12-18 09:00:00")]}  # Friday: 3, over the weekend
        self.assertEqual(self.found([task(1), task(2), task(3)], chats)["waiting"], [(3, 3), (1, 2)])
        self.assertEqual(self.found([task(2)], chats, reply_days=1)["waiting"], [(2, 1)])

    def test_idle_only_in_a_first_stage(self):
        items = [task(1, stage="New", moved="2026-12-16 08:00:00"), task(2, stage="New", moved="2026-12-17 08:00:00"),
                 task(3, moved="2026-11-01 08:00:00"), task(4, stage="Backlog", moved="2026-11-01 08:00:00")]
        self.assertEqual(self.found(items)["idle"], [(1, 7)])
        self.assertEqual(self.found(items, new_stages=("New", "Backlog"))["idle"], [(4, 52), (1, 7)])

    def test_overdue(self):
        items = [task(1, deadline="2026-12-20 10:00:00"), task(2, deadline="2026-12-23 18:00:00"), task(3, deadline="2026-12-23")]
        self.assertEqual(self.found(items)["overdue"], [(1, 3), (3, 0)])


class TestSection(unittest.TestCase):
    def test_flagged_only_when_a_customer_waits_or_nobody_is_responsible(self):
        empty = {"unassigned": [], "waiting": [], "idle": [], "overdue": []}
        self.assertFalse(tasks.section(empty)[1])
        self.assertFalse(tasks.section(dict(empty, idle=[(task(1), 9)], overdue=[(task(2), 3)]))[1])
        self.assertTrue(tasks.section(dict(empty, waiting=[(task(1), 3)]))[1])
        self.assertTrue(tasks.section(dict(empty, unassigned=[(task(1), 0)]))[1])

    def test_lines_name_the_task_and_link_it(self):
        found = {"unassigned": [], "waiting": [(task(12, name="Raport"), 3)], "idle": [], "overdue": []}
        lines, _ = tasks.section(found, "https://erp.example")
        self.assertIn("[#12 Raport 12 (Client SRL)](https://erp.example/web#id=12&model=project.task&view_type=form) 3 zile", lines[0])
        self.assertTrue(lines[1].endswith("fără responsabil: 0"))

    def test_old_tasks_are_only_counted_and_do_not_flag(self):
        found = {"unassigned": [(task(1, users=()), 400)], "waiting": [(task(2), 60), (task(3), 59)],
                 "idle": [(task(4), 900)], "overdue": []}
        lines, flagged = tasks.section(found)
        self.assertTrue(flagged)  # task 3 is recent
        self.assertIn("lucrătoare: 1 (#3 Task 3 (Client SRL) 59 zile); și 1 mai vechi de 60 de zile", lines[0])
        self.assertEqual(lines[1], "- fără responsabil: 0; și 1 mai vechi de 60 de zile")
        self.assertNotIn("#4", lines[2])
        self.assertFalse(tasks.section(dict(found, waiting=[(task(2), 60)]))[1])
        self.assertTrue(tasks.section(dict(found, waiting=[(task(2), 60)]), old_days=90)[1])

    def test_a_long_list_is_cut(self):
        found = {"unassigned": [(task(n, users=()), 0) for n in range(20)], "waiting": [], "idle": [], "overdue": []}
        self.assertIn("și încă 5", tasks.section(found)[0][1])


class TestCollect(unittest.TestCase):
    cap = 80  # what the server gives in one call

    def collect(self, items, chats, total=None):
        calls = []

        def call(tool, **arguments):
            calls.append((tool, arguments))
            if tool == "search" and arguments["model"] == "res.users":
                return {"records": USERS}
            if tool == "search":
                page = items[arguments["offset"]:arguments["offset"] + min(arguments["limit"], self.cap)]
                return {"records": page, "total": total or len(items)}
            return {"messages": chats.get(arguments["record_id"], [])}

        self.pauses = []
        with mock.patch.dict(os.environ, {"MCP_URL": "https://erp.example/mcp"}):
            return tasks.collect(NOW, call, self.pauses.append), calls

    def test_reads_only_the_open_tasks_and_the_chatter_of_those_with_a_customer(self):
        items = [task(1), task(2, partner=False, users=())]
        (lines, flagged), calls = self.collect(items, {1: [said("Client SRL, Dan", "2026-12-18 09:00:00")]})
        self.assertTrue(flagged)
        self.assertEqual(lines[0], "Taskuri deschise: 2.")
        self.assertIn("https://erp.example/web#id=1&", lines[1])
        self.assertEqual([a["record_id"] for t, a in calls if t == "read_chatter"], [1])
        search = next(a for t, a in calls if t == "search" and a["model"] == "project.task")
        self.assertIn(["stage_id.fold", "=", False], search["domain"])
        self.assertTrue({t for t, _ in calls} <= {"search", "read_chatter"})  # nothing that writes
        self.assertEqual(self.pauses, [1.5])  # one pause for each chatter read

    def test_keeps_the_waiting_tasks_of_each_user_without_the_old_ones(self):
        calls, kept = [], {}

        def call(tool, **arguments):
            if tool == "search" and arguments["model"] == "res.users":
                return {"records": USERS}
            if tool == "search":
                return {"records": [task(1, users=(1, 2)), task(2), task(3)][arguments["offset"]:], "total": 3}
            day = {1: "2026-12-18", 2: "2026-12-17", 3: "2026-01-05"}[arguments["record_id"]]
            return {"messages": [said("Client SRL, Dan", day + " 09:00:00")]}

        with mock.patch.dict(os.environ, {"MCP_URL": "https://erp.example/mcp"}):
            tasks.collect(NOW, call, calls.append, kept)
        self.assertEqual(kept["waiting"], {1: 2, 2: 1})

    def test_the_tasks_are_read_in_pages(self):
        self.cap = 2
        (lines, _), calls = self.collect([task(n, partner=False) for n in range(1, 6)], {})
        self.assertEqual(lines[0], "Taskuri deschise: 5.")
        self.assertEqual([a["offset"] for t, a in calls if t == "search" and a["model"] == "project.task"], [0, 2, 4])
        self.assertNotIn("doar primele", lines[-1])

    def test_says_when_not_every_task_was_read(self):
        (lines, _), _ = self.collect([task(1)], {}, total=400)
        self.assertIn("doar primele 1 din 400", lines[-1])


class TestCall(unittest.TestCase):
    ENV = {"MCP_URL": "https://erp.example/mcp", "MCP_KEY": "k"}

    def call(self, answers):
        answers, waits = list(answers), []

        def urlopen(request, timeout=None):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return mock.Mock(read=lambda: json.dumps(answer).encode())

        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(tasks.urllib.request, "urlopen", urlopen), \
                mock.patch.object(tasks, "sleep", waits.append):
            return tasks.call("search", model="project.task"), waits

    @staticmethod
    def ok(data):
        return {"result": {"content": [{"type": "text", "text": json.dumps(data)}]}}

    @staticmethod
    def limited(retry_after="7"):
        return tasks.urllib.error.HTTPError("u", 429, "TOO MANY REQUESTS", {"Retry-After": retry_after}, None)

    def test_the_answer_is_parsed(self):
        self.assertEqual(self.call([self.ok({"records": [1]})]), ({"records": [1]}, []))

    def test_a_rate_limit_is_waited_out(self):
        data, waits = self.call([self.limited(), self.limited("500"), self.ok({"records": []})])
        self.assertEqual((data, waits), ({"records": []}, [8, 91]))

    def test_a_rate_limit_that_does_not_end_is_an_error(self):
        with self.assertRaises(tasks.urllib.error.HTTPError):
            self.call([self.limited()] * (tasks.RETRIES + 1))

    def test_an_error_of_the_tool_is_raised_not_read_as_data(self):
        refused = {"result": {"isError": True, "content": [{"type": "text", "text": "The model project.task is not available"}]}}
        with self.assertRaises(RuntimeError) as error:
            self.call([refused])
        self.assertIn("not available", str(error.exception))
        with self.assertRaises(tasks.urllib.error.HTTPError):
            self.call([tasks.urllib.error.HTTPError("u", 403, "Forbidden", {}, None)])


class TestReport(unittest.TestCase):
    def test_the_section_is_in_the_report_of_tibi_check(self):
        spec = importlib.util.spec_from_file_location("zeus_tibi_check_tasks", ROOT / "zeus" / "tibi_check.py")
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        text, flagged = check.report(NOW, "true", "propunere", "2026-12-19", None, None, None, None, [], (["- x: 1"], True))
        self.assertIn("**4. Taskurile din proiecte**\n- x: 1", text)
        self.assertTrue(flagged)
        text, flagged = check.report(NOW, "true", "propunere", "2026-12-19", None, None, None, None, [])
        self.assertNotIn("Taskurile", text)
        self.assertFalse(flagged)


if __name__ == "__main__":
    unittest.main()

"""Tests of zeus/watch.py: when Zeus restarts Tibi and starts Hermes, and when it lets them be.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import datetime
import importlib.util
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("zeus_watch", ROOT / "zeus" / "watch.py")
watch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watch)

UTC = datetime.timezone.utc
MONDAY_NOON = datetime.datetime(2026, 12, 14, 10, 0, tzinfo=UTC)  # 12:00 in Romania

WORK = """4 tickets (#id | stage | customer | project | assigned | priority | created | title)
#1 | New | A | P (#1) | - | 0 | 2026-12-14 | seen
#2 | New | A | P (#1) | - | 0 | 2026-12-14 | left
#3 | New | A | P (#1) | - | 0 | 2026-12-01 | before start
#4 | In Progress | A | P (#1) | Ana | 0 | 2026-12-14 | not new"""


class TestTibi(unittest.TestCase):
    def test_left(self):
        self.assertEqual(watch.tibi_left(WORK, {1}, "2026-12-10"), {2})

    def decide(self, **kw):
        args = dict(now=MONDAY_NOON, enabled="true", active=[], left={2}, last=set(), restarts_today=0, limit=10)
        args.update(kw)
        return watch.tibi_decide(**args)

    def test_restart_when_tickets_are_left(self):
        go, reason = self.decide()
        self.assertTrue(go)
        self.assertIn("#2", reason)

    def test_not_when(self):
        cases = {
            "oprit": dict(enabled="false"),
            "ferestrei": dict(now=datetime.datetime(2026, 12, 14, 17, 0, tzinfo=UTC)),  # 19:00
            "weekend": dict(now=datetime.datetime(2026, 12, 13, 10, 0, tzinfo=UTC)),
            "lucrează": dict(active=[{"id": 1}]),
            "nimic de făcut": dict(left=set()),
            "nu a avansat": dict(last={2}),
            "plafonul": dict(restarts_today=10),
        }
        for word, kw in cases.items():
            go, reason = self.decide(**kw)
            self.assertFalse(go, word)
            if word != "weekend":
                self.assertIn(word, reason)


class TestTibiReplies(unittest.TestCase):
    def next(self, **kw):
        args = dict(now=MONDAY_NOON, enabled="true", active=[], left=set(), last=set(), replies={9, 5},
                    restarts_today=0, limit=10, per_run=5)
        args.update(kw)
        return watch.tibi_next(**args)

    def test_open_tickets(self):
        self.assertEqual(watch.tibi_open(WORK), {4})

    def test_new_tickets_first(self):
        task, tickets, _ = self.next(left={2})
        self.assertEqual((task, tickets), ("noi", [2]))

    def test_replies_when_nothing_new(self):
        task, tickets, reason = self.next()
        self.assertEqual((task, tickets), ("revizuire", [5, 9]))
        self.assertIn("#5", reason)

    def test_replies_when_new_tickets_are_stuck(self):
        task, tickets, _ = self.next(left={2}, last={2})
        self.assertEqual(task, "revizuire")

    def test_replies_wait(self):
        for kw in (dict(active=[{"id": 1}]), dict(enabled="false"), dict(restarts_today=10),
                   dict(now=datetime.datetime(2026, 12, 14, 17, 0, tzinfo=UTC))):
            task, _, reason = self.next(**kw)
            self.assertIsNone(task, kw)
            self.assertIn("așteaptă", reason)

    def test_per_run(self):
        _, tickets, _ = self.next(replies={1, 2, 3}, per_run=2)
        self.assertEqual(tickets, [1, 2])

    def test_nothing(self):
        task, _, reason = self.next(replies=set())
        self.assertIsNone(task)
        self.assertIn("nimic de făcut", reason)


class TestTibiQueue(unittest.TestCase):
    """A customer's reply leaves the queue only once GitHub accepted the start."""

    NOW = datetime.datetime(2026, 12, 15, 12, 0, tzinfo=datetime.timezone.utc)  # Tuesday, 14:00 RO

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.replies = Path(folder.name) / "state" / "replies.txt"
        self.outputs = Path(folder.name) / "output"
        env = {
            "REPO": "o/tibi", "GITHUB_TOKEN": "x", "TIBI_ENABLED": "true", "TIBI_LIMIT": "20",
            "START": "2026-12-11", "SEEN_FILE": "", "STATE_FILE": str(self.replies.with_name("tibi.txt")),
            "REPLIES_FILE": str(self.replies), "GITHUB_OUTPUT": str(self.outputs),
            "EVENT": "ticket-reply", "TICKETS": "10130,10139",
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_tibi(self, post=None, mcp=None, active=None, dry_run=False):
        """The HTTP calls faked; returns the inputs of the accepted starts."""
        started = []

        def gh(path, data=None, token=None):
            if data is None:
                return {"workflow_runs": []}
            if post:
                raise post
            started.append(data["inputs"])

        with (
            mock.patch.object(watch, "gh", gh),
            mock.patch.object(watch, "mcp", mcp or mock.Mock(return_value="")),
            mock.patch.object(watch, "tibi_left", return_value=set()),
            mock.patch.object(watch, "tibi_open", return_value={9279, 10130, 10139}),
            mock.patch.object(watch, "active_runs", active or mock.Mock(side_effect=[[], [{"id": 1}]])),
        ):
            watch.run_tibi(self.NOW, dry_run)
        return started

    def saved(self):
        return self.outputs.exists() and "state=true" in self.outputs.read_text()

    def test_start_refused_keeps_the_replies(self):
        error = urllib.error.HTTPError("u", 422, "Unprocessable Entity", {}, None)
        with self.assertRaises(urllib.error.HTTPError):
            self.run_tibi(post=error)
        self.assertEqual(watch.read_ids(str(self.replies)), {10130, 10139})
        self.assertTrue(self.saved())
        # The next run, woken by another customer's reply, takes them all.
        with mock.patch.dict(os.environ, {"TICKETS": "9279"}):
            started = self.run_tibi()
        self.assertEqual([s["tickets"] for s in started], ["9279,10130,10139"])
        self.assertEqual(watch.read_ids(str(self.replies)), set())

    def test_odoo_down_keeps_the_replies(self):
        with self.assertRaises(urllib.error.URLError):
            self.run_tibi(mcp=mock.Mock(side_effect=urllib.error.URLError("down")))
        self.assertEqual(watch.read_ids(str(self.replies)), {10130, 10139})
        self.assertTrue(self.saved())

    def test_started_but_not_seen_is_not_started_twice(self):
        active = mock.Mock(side_effect=[[], urllib.error.URLError("down")])
        self.assertEqual(len(self.run_tibi(active=active)), 1)
        self.assertEqual(watch.read_ids(str(self.replies)), set())

    def test_dry_run_writes_nothing(self):
        self.assertEqual(self.run_tibi(dry_run=True), [])
        self.assertFalse(self.replies.exists())
        self.assertFalse(self.saved())


class TestHermes(unittest.TestCase):
    def decide(self, **kw):
        last = MONDAY_NOON - datetime.timedelta(hours=2)
        args = dict(
            now=MONDAY_NOON,
            enabled="true",
            active=[],
            last_success=last,
            heads={"o/bitshop@19.0": MONDAY_NOON - datetime.timedelta(minutes=30), "o/l10n@19.0": last - datetime.timedelta(days=1)},
            settle=15,
            gap=60,
        )
        args.update(kw)
        return watch.hermes_decide(**args)

    def test_start_on_news(self):
        go, reason = self.decide()
        self.assertTrue(go)
        self.assertIn("o/bitshop@19.0", reason)
        self.assertNotIn("l10n", reason)

    def test_first_run_ever(self):
        go, _ = self.decide(last_success=None)
        self.assertTrue(go)

    def test_not_when(self):
        cases = {
            "oprit": dict(enabled=""),
            "lucrează": dict(active=[{"id": 1}]),
            "nimic nou": dict(heads={"o/bitshop@19.0": MONDAY_NOON - datetime.timedelta(hours=3)}),
            "aștept": dict(heads={"o/bitshop@19.0": MONDAY_NOON - datetime.timedelta(minutes=5)}),
            "între rulări": dict(last_success=MONDAY_NOON - datetime.timedelta(minutes=40)),
        }
        for word, kw in cases.items():
            go, reason = self.decide(**kw)
            self.assertFalse(go, word)
            self.assertIn(word, reason)


if __name__ == "__main__":
    unittest.main()

"""Tests of cancel-on-merge/cancel.py: which runs of a merged head are cancelled.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
ENV = {"GH_TOKEN": "x", "REPO": "o/r", "HEAD_SHA": "abc", "SELF_RUN": "1", "KEEP": "ci-gate other"}

spec = importlib.util.spec_from_file_location("cancel_on_merge", ROOT / "cancel-on-merge" / "cancel.py")
cancel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cancel)


class Api:
    """GitHub as cancel.py sees it: `listed` is status -> runs, `refused` the ids not cancellable."""

    def __init__(self, listed=None, refused=(), broken=False):
        self.listed, self.refused, self.broken, self.posts, self.gets = listed or {}, set(refused), broken, [], []

    def __call__(self, method, path):
        if method == "POST":
            run_id = int(path.split("/")[-2])
            if run_id in self.refused:
                raise urllib.error.HTTPError(path, 409, "Conflict", None, None)
            self.posts.append(run_id)
            return {}
        self.gets.append(path)
        if self.broken:
            raise urllib.error.URLError("no route")
        status = path.split("status=")[1].split("&")[0]
        page = int(path.split("&page=")[1])
        return {"workflow_runs": self.listed.get(status, [])[(page - 1) * 100:page * 100]}


def run(run_id, name="tests"):
    return {"id": run_id, "name": name}


class TestCancel(unittest.TestCase):
    def main(self, api):
        out = io.StringIO()
        with mock.patch.dict(os.environ, ENV), mock.patch.object(cancel, "api", api), \
                contextlib.redirect_stdout(out):
            code = cancel.main()
        return code, out.getvalue()

    def test_runs_of_every_open_status_are_cancelled(self):
        api = Api({"queued": [run(2)], "in_progress": [run(3, "argus")], "waiting": [run(4)]})
        code, out = self.main(api)
        self.assertEqual((code, api.posts), (0, [2, 3, 4]))
        self.assertIn("3 run(s) cancelled.", out)
        self.assertEqual(len(api.gets), len(cancel.STATUSES))

    def test_itself_and_the_kept_workflows_are_left(self):
        api = Api({"in_progress": [run(1, "cancel-on-merge"), run(5, "ci-gate"), run(6, "other"), run(7, "ci-gate-2")]})
        self.assertEqual(self.main(api)[0], 0)
        self.assertEqual(api.posts, [7])

    def test_all_pages_are_read(self):
        api = Api({"queued": [run(n) for n in range(10, 260)]})
        self.main(api)
        self.assertEqual(len(api.posts), 250)
        self.assertEqual(sum("status=queued" in path for path in api.gets), 3)

    def test_a_run_listed_twice_is_cancelled_once(self):
        api = Api({"queued": [run(2)], "pending": [run(2)]})
        self.main(api)
        self.assertEqual(api.posts, [2])

    def test_a_run_that_cannot_be_cancelled_is_only_reported(self):
        api = Api({"queued": [run(2), run(3)]}, refused=[2])
        code, out = self.main(api)
        self.assertEqual((code, api.posts), (0, [3]))
        self.assertIn("could not cancel 2", out)

    def test_nothing_to_cancel(self):
        code, out = self.main(Api())
        self.assertEqual(code, 0)
        self.assertIn("Nothing left to cancel.", out)

    def test_a_failure_to_list_is_red(self):
        api = Api(broken=True)
        code, out = self.main(api)
        self.assertEqual((code, api.posts), (1, []))
        self.assertIn("::error::", out)
        self.assertNotIn("Nothing left", out)


if __name__ == "__main__":
    unittest.main()

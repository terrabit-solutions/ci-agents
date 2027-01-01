"""Tests of hefaistos/gate.py: whose new issues start a reproduction.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
ENV = {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "1", "VERSIONS": "19.0,20.0",
       "TRUSTED_BOTS": "tibi[bot]", "DAILY_LIMIT": "30", "WORKFLOW_REF": "o/r/.github/workflows/hefaistos.yml@x"}
with mock.patch.dict(os.environ, ENV):
    SPEC = importlib.util.spec_from_file_location("hefaistos_gate", ROOT / "hefaistos" / "gate.py")
    gate = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(gate)


class TestAuthor(unittest.TestCase):
    def opened(self, login, association, permission=None):
        """Run the gate on a new issue: (started, the paths it asked GitHub for)."""
        asked = []

        def api(path, allow_404=False):
            asked.append(path)
            if "/collaborators/" in path:
                return permission and {"permission": permission}
            return {"workflow_runs": []} if "/runs?" in path else {"name": "x"}

        issue = {"number": 7, "state": "open", "title": "[mod_x] it fails", "user": {"login": login},
                 "labels": [{"name": "bug"}, {"name": "19.0"}], "author_association": association}
        with tempfile.TemporaryDirectory() as tmp:
            event, out = Path(tmp, "event.json"), Path(tmp, "out")
            event.write_text(json.dumps({"action": "opened", "sender": {"login": login}, "issue": issue}))
            env = {**ENV, "GITHUB_EVENT_PATH": str(event), "GITHUB_OUTPUT": str(out), "GITHUB_EVENT_NAME": "issues",
                   "RUNNER_TEMP": tmp}
            with mock.patch.dict(os.environ, env), mock.patch.object(gate, "api", api), redirect_stdout(io.StringIO()):
                try:
                    gate.main()
                except SystemExit as end:
                    self.assertFalse(end.code)
            return "run=true" in out.read_text(), asked

    def test_a_person_with_write_access_whatever_the_event_says(self):
        for permission in ("admin", "maintain", "write"):
            self.assertTrue(self.opened("ana", "CONTRIBUTOR", permission)[0], permission)

    def test_without_write_access_nothing_starts(self):
        for permission in ("read", "triage", "none", None):
            self.assertFalse(self.opened("eve", "NONE", permission)[0], permission)

    def test_members_and_trusted_bots_need_no_question(self):
        for login, association in (("ana", "MEMBER"), ("tibi[bot]", "NONE")):
            started, asked = self.opened(login, association)
            self.assertTrue(started, login)
            self.assertFalse([p for p in asked if "/collaborators/" in p])


if __name__ == "__main__":
    unittest.main()

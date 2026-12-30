"""Tests of pacioli/comment.sh and release.sh, with a fake gh that records its calls.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE_GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$CALLS"
case "$*" in
  *"pulls/7 --jq"*) echo "$LIVE_HEAD" ;;
  *DELETE*|*requested_reviewers*) ;;
  *pulls/7/reviews*) echo '{"at": "2026-12-16T09:00:00Z", "on": "abc", "body": "al doilea"}' ;;
  *pulls/7/comments*) ;;
  *issues/7/comments*) echo '{"at": "2026-12-16T08:00:00Z", "on": "PR", "body": "primul"}' ;;
  *issues/7/labels*) printf 'wip\\nneeds-pacioli\\n' ;;
esac
"""
HEAD = "## Verificare Pacioli\n\n"


class Scripts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "gh").write_text(FAKE_GH)
        (self.tmp / "gh").chmod(0o755)
        self.calls = self.tmp / "calls"

    def run_script(self, name, *args, live="abc"):
        env = {
            **os.environ, "PATH": f"{self.tmp}:{os.environ['PATH']}", "CALLS": str(self.calls),
            "RUNNER_TEMP": str(self.tmp), "PR_NUMBER": "7", "HEAD_SHA": "abc", "REPO": "o/r", "LIVE_HEAD": live,
        }
        return subprocess.run(["bash", str(ROOT / "pacioli" / name), *args], env=env, capture_output=True, text=True)

    def called(self):
        return self.calls.read_text() if self.calls.exists() else ""

    def test_comment_posts_each_verdict_with_the_commit(self):
        for verdict in ("OK", "De corectat", "De clarificat", "Fără obiect"):
            with self.subTest(verdict):
                self.assertEqual(self.run_script("comment.sh", f"{HEAD}Verdict: {verdict}\n\nde ce").returncode, 0)
                self.assertIn("Commit: abc", self.called())
                self.assertEqual((self.tmp / "pacioli-verdict").read_text(), verdict + "\n")
                (self.tmp / "pacioli-verdict").unlink()

    def test_comment_refuses(self):
        for text in (
            "## Pre-verificare Pacioli\n\nVerdict: OK",
            "## Verificare Pacioli: gata\nVerdict: OK",
            HEAD + "fără verdict",
            HEAD + "Verdict: OK, cu rezerve",
            HEAD + "Verdict: OK\nVerdict: De corectat",
            HEAD + "Verdict: OK\nCommit: def",
        ):
            with self.subTest(text):
                self.assertEqual(self.run_script("comment.sh", text).returncode, 2)
        self.assertEqual(self.called(), "")

    def test_comment_posts_once(self):
        self.run_script("comment.sh", HEAD + "Verdict: De corectat")
        self.assertEqual(self.run_script("comment.sh", HEAD + "Verdict: OK").returncode, 2)

    def test_workflow_allows_only_the_script_by_both_paths(self):
        text = (ROOT / ".github/workflows/pacioli.yml").read_text()
        allowed = next(line for line in text.splitlines() if "--allowedTools" in line)
        self.assertEqual(
            re.findall(r"Bash\((.*?)\)", allowed),
            [".pacioli/comment.sh:*", "${{ github.workspace }}/.pacioli/comment.sh:*"],
        )

    def test_release_on_a_passing_verdict(self):
        for verdict in ("OK", "Fără obiect"):
            with self.subTest(verdict):
                self.assertEqual(self.run_script("release.sh", verdict).returncode, 0)
                self.assertIn("DELETE repos/o/r/issues/7/labels/needs-pacioli", self.called())
                self.calls.unlink()

    def test_label_stays(self):
        for verdict in ("De corectat", "De clarificat", ""):
            self.assertEqual(self.run_script("release.sh", verdict).returncode, 0)
        self.assertEqual(self.run_script("release.sh", "OK", live="new").returncode, 0)
        self.assertNotIn("DELETE", self.called())

    def test_only_unclear_asks_the_consultant(self):
        for verdict in ("OK", "De corectat", "Fără obiect", ""):
            self.assertEqual(self.run_script("ask.sh", verdict, "ana").returncode, 0)
        self.assertEqual(self.run_script("ask.sh", "De clarificat", "").returncode, 0)
        self.assertEqual(self.called(), "")
        self.assertEqual(self.run_script("ask.sh", "De clarificat", "ana").returncode, 0)
        self.assertIn("requested_reviewers -f reviewers[]=ana", self.called())

    def test_answers_oldest_first(self):
        out = self.run_script("consultant_answers.sh", "ana").stdout
        self.assertLess(out.index("primul"), out.index("al doilea"))
        self.assertEqual(self.run_script("consultant_answers.sh", "").stdout, "")


if __name__ == "__main__":
    unittest.main()

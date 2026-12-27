"""Tests of argus/pr_diff.sh: the diff of a PR that GitHub refuses to build.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "argus" / "pr_diff.sh"

# gh: `pr diff` answers as GITHUB_DIFF says, `api .../compare/...` gives MERGE_BASE.
GH = """#!/usr/bin/env bash
if [ "$1 $2" = "pr diff" ]; then
  [ -n "$GITHUB_DIFF" ] || { echo "HTTP 406: PullRequest.diff too_large" >&2; exit 1; }
  echo "$GITHUB_DIFF"
else
  echo "$MERGE_BASE"
fi
"""


class TestPrDiff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        gh = self.tmp / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(GH)
        gh.chmod(0o755)
        self.env = dict(
            os.environ, PATH=f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com",
            GH_TOKEN="x", REPO="o/r", PR_NUMBER="1", GITHUB_DIFF="",
        )
        # A PR of more than 20000 lines, on a base branch that moved on after it forked.
        self.origin = self.tmp / "origin"
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.origin))
        for key in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant"):
            self.git(self.origin, "config", key, "true")
        fork = self.commit("kept.txt", "old\n")
        self.git(self.origin, "switch", "-q", "-c", "pr")
        head = self.commit("big.po", "".join(f"line {i}\n" for i in range(25000)))
        self.git(self.origin, "switch", "-q", "main")
        base = self.commit("other.txt", "only on the base branch\n")
        self.env.update(MERGE_BASE=fork, BASE_SHA=base, HEAD_SHA=head)

    def git(self, cwd, *args):
        return subprocess.run(
            ["git", "-C", str(cwd), *args], env=self.env, check=True,
            capture_output=True, text=True,
        ).stdout.strip()

    def commit(self, name, content):
        (self.origin / name).write_text(content)
        self.git(self.origin, "add", name)
        self.git(self.origin, "commit", "-q", "-m", name)
        return self.git(self.origin, "rev-parse", "HEAD")

    def diff(self, *clone_args):
        work = self.tmp / "work"
        self.git(self.tmp, "clone", "-q", *clone_args, self.origin.as_uri(), str(work))
        out = self.tmp / "pr.diff"
        subprocess.run(["bash", str(SCRIPT), str(out)], cwd=work, env=self.env,
                       check=True, capture_output=True)
        return work, out.read_text()

    def test_github_diff_is_kept(self):
        self.env["GITHUB_DIFF"] = "the diff of GitHub"
        _work, diff = self.diff("--depth=1")
        self.assertEqual(diff, "the diff of GitHub\n")

    def test_large_diff_on_a_shallow_partial_clone(self):
        _work, diff = self.diff("--depth=1", "--filter=blob:none")
        self.assertEqual(sum(line.startswith("+line ") for line in diff.splitlines()), 25000)
        self.assertIn("diff --git a/big.po b/big.po", diff)
        # From the merge base: what the base branch added since is not the PR's.
        self.assertNotIn("other.txt", diff)

    def test_full_clone_stays_full(self):
        work, diff = self.diff()
        self.assertIn("+line 24999", diff)
        self.assertEqual(self.git(work, "rev-parse", "--is-shallow-repository"), "false")

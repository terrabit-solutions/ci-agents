#!/usr/bin/env python3
"""Cancels the runs still queued or in progress on the head of a merged PR.

    python3 -I cancel-on-merge/cancel.py

Standard library only: the VPS runners have no gh. Not cancelled: this run and the
workflows named in KEEP (ci-gate, a required status that must end). A run that cannot be
cancelled (it ended meanwhile) is only reported; a failure to list the runs ends the job
red, so a job that could not look never says "nothing left to cancel".

Environment: GH_TOKEN, REPO, HEAD_SHA, SELF_RUN, KEEP (space-separated workflow names).
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
STATUSES = ("queued", "in_progress", "waiting", "pending", "requested")


def api(method: str, path: str):
    request = urllib.request.Request(
        f"{API}/{path}", method=method, data=b"" if method == "POST" else None,
        headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + os.environ["GH_TOKEN"]})
    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read()
        return json.loads(body) if body else {}


def runs(repo: str, sha: str) -> dict:
    """id -> workflow name of the runs of the head that have not ended."""
    found = {}
    for status in STATUSES:
        page = 1
        while True:
            query = urllib.parse.urlencode({"head_sha": sha, "status": status, "per_page": 100, "page": page})
            batch = api("GET", f"repos/{repo}/actions/runs?{query}").get("workflow_runs") or []
            found.update({run["id"]: run.get("name") or "" for run in batch})
            if len(batch) < 100:
                break
            page += 1
    return found


def cancel(repo: str, sha: str, self_run: str, keep: set) -> list:
    """The ids of the runs cancelled."""
    cancelled = []
    for run_id, name in sorted(runs(repo, sha).items()):
        if str(run_id) == str(self_run) or name in keep:
            continue
        try:
            api("POST", f"repos/{repo}/actions/runs/{run_id}/cancel")
        except urllib.error.URLError as error:
            print(f"could not cancel {run_id} ({name}): {error}")
            continue
        print(f"cancelled {run_id} ({name})")
        cancelled.append(run_id)
    return cancelled


def main() -> int:
    env = os.environ
    try:
        done = cancel(env["REPO"], env["HEAD_SHA"], env.get("SELF_RUN", ""), set(env.get("KEEP", "").split()))
    except urllib.error.URLError as error:
        print(f"::error::could not list the runs of {env['HEAD_SHA']}: {error}")
        return 1
    print(f"{len(done)} run(s) cancelled." if done else "Nothing left to cancel.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

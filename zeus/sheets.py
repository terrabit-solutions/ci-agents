#!/usr/bin/env python3
"""Zeus's night sheets: the PRs Mentor left red get their consultant sheet written. No AI here.

    python3 -I zeus/sheets.py              # in the workflow: label at most one PR
    python3 -I zeus/sheets.py --dry-run    # at any hour: say what it would choose, change nothing

Mentor's review (mentor.yml) only checks the sheets and fails when one is missing or
incomplete. The full flow (mentor_full.yml) writes them, on the PRs labelled "mentor-full".
At night Zeus sets that label on one PR a run, so the sheet is there in the morning.

A candidate is an open PR to VERSION, not a draft, from the repository itself, not a
reproduction of Hefaistos (those are on the full flow already), with none of the labels in
REFUSED, whose last Mentor review:
- ran on the present head, QUIET_MINUTES ago or more (someone may still be working on it);
- failed because of its findings (the step FINDINGS_STEP), not for a technical reason.
It must also merge into VERSION: on a PR with conflicts GitHub starts no pull_request workflow,
so the label would use up its only try and a place of the night for nothing.
One try a PR: a PR that ever had the label "mentor-full" is left to a person, also when the
label was removed. A PR labelled "automerge" is left out, or it would merge with a sheet
nobody read. The oldest PR first.

Only inside WINDOW (Romanian time), the last one SHEET_MINUTES before it closes, at most
SHEET_LIMIT a night, and none while a full run is queued or in progress.

Environment: GITHUB_TOKEN (pull requests, issues, actions read on REPO), REPO (owner/name),
LABEL_TOKEN (pull requests write; only without --dry-run; an app's token, since a label set
with the workflow's own GITHUB_TOKEN starts no workflow), VERSION (default 19.0),
SHEET_LIMIT (default 0: off), WINDOW (default 20-05), SHEET_MINUTES (default 120),
QUIET_MINUTES (default 60), LABELERS (default hefaistos-terrabit[bot]), NOW (ISO time,
tests), GITHUB_STEP_SUMMARY.
"""

import argparse
import datetime
import importlib.util
import os
import sys
import time
import urllib.parse
from pathlib import Path

# By path: "queue" is also a module of the standard library, and python3 -I leaves this
# directory out of sys.path.
_SPEC = importlib.util.spec_from_file_location("zeus_queue", Path(__file__).resolve().parent / "queue.py")
queue = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(queue)

LABEL = "mentor-full"
REFUSED = ("wip", "mentor-skip", "mentor-ok", "automerge", "no-merge", LABEL)
REVIEW = "mentor.yml"
FULL = "mentor_full.yml"
FINDINGS_STEP = "Fail while blocking findings are left"


# --- the choice (pure, tested) ----------------------------------------------------------


def refusal(pull, repo, version):
    """Why the PR is not a candidate (its Mentor review not looked at), or None."""
    labels = {label["name"].lower() for label in pull.get("labels", [])}
    if pull["base"]["ref"] != version:
        return f"not to {version}"
    if pull.get("draft"):
        return "a draft"
    if (pull["head"].get("repo") or {}).get("full_name") != repo:
        return "from a fork"
    if pull["head"]["ref"].startswith(f"{version}-repro-"):
        return "a reproduction, on the full flow already"
    refused = [name for name in REFUSED if name in labels]
    return f"labelled {', '.join(refused)}" if refused else None


def review_refusal(run, now, quiet):
    """Why the last Mentor review on the head does not ask for a sheet, or None."""
    if not run:
        return "no Mentor review on its head"
    if run["status"] != "completed":
        return "the Mentor review is running"
    if run["conclusion"] != "failure":
        return f"the Mentor review is not red ({run['conclusion']})"
    # The run starts at the push, so its creation dates the push (a commit date may be older).
    if now - queue.parse_time(run["created_at"]) < quiet:
        return f"pushed less than {int(quiet.total_seconds() // 60)} minutes ago"
    return None


def has_findings(jobs):
    """True when the review failed on its findings, not for a technical reason."""
    return any(
        step["name"] == FINDINGS_STEP and step.get("conclusion") == "failure"
        for job in jobs
        for step in job.get("steps") or []
    )


def was_labelled(events):
    return any(e["event"] == "labeled" and (e.get("label") or {}).get("name") == LABEL for e in events)


def labelled_since(events, since, labelers):
    """The PRs that got the label from Zeus since the time."""
    return {
        e["issue"]["number"]
        for e in events
        if e["event"] == "labeled"
        and (e.get("label") or {}).get("name") == LABEL
        and (e.get("actor") or {}).get("login") in labelers
        and queue.parse_time(e["created_at"]) >= since
    }


def conflict_refusal(mergeable, version):
    """Why the full flow would not start on the PR, or None."""
    if mergeable is None:
        return "GitHub has not said yet whether it has conflicts, looked at again on the next run"
    return None if mergeable else f"conflicts with {version}: no workflow starts on it until somebody solves them"


def choose(github, pulls, repo, version, now, quiet):
    """The first candidate, the oldest first (or None), and the reasons of those left out."""
    skipped = []
    for pull in sorted(pulls, key=lambda p: (p["created_at"], p["number"])):
        reason = refusal(pull, repo, version)
        if not reason:
            run = github.last_review(pull["head"]["sha"])
            reason = review_refusal(run, now, quiet)
            if not reason and not has_findings(github.jobs(run["id"])):
                reason = "the Mentor review failed for a technical reason"
            if not reason and was_labelled(github.events(pull["number"])):
                reason = f"had {LABEL} once, left to a person"
            if not reason:
                reason = conflict_refusal(github.mergeable(pull["number"]), version)
        if not reason:
            return pull, skipped
        skipped.append((pull, reason))
    return None, skipped


# --- GitHub -----------------------------------------------------------------------------


class GitHub(queue.GitHub):
    def pulls(self, version):
        query = urllib.parse.urlencode({"state": "open", "base": version})
        return list(self.pages(f"repos/{self.repo}/pulls?{query}"))

    def mergeable(self, number, tries=4, wait=3):
        """True, False, or None when GitHub is still computing it: the first read only asks for it."""
        for n in range(tries):
            value = self.request(f"repos/{self.repo}/pulls/{number}")["mergeable"]
            if value is not None or n == tries - 1:
                return value
            time.sleep(wait)

    def last_review(self, sha):
        query = urllib.parse.urlencode({"head_sha": sha, "per_page": 100})
        runs = self.request(f"repos/{self.repo}/actions/workflows/{REVIEW}/runs?{query}")["workflow_runs"]
        # A label or a review may leave a skipped run after the one that checked the sheets.
        runs = [r for r in runs if r.get("conclusion") != "skipped"]
        return max(runs, key=lambda r: (r["created_at"], r["id"]), default=None)

    def jobs(self, run_id):
        return self.request(f"repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100")["jobs"]

    def events(self, number):
        return list(self.pages(f"repos/{self.repo}/issues/{number}/events"))

    def events_since(self, since):
        """The events of all issues and PRs since the time; GitHub lists the newest first."""
        found = []
        for event in self.pages(f"repos/{self.repo}/issues/events"):
            if queue.parse_time(event["created_at"]) < since:
                break
            found.append(event)
        return found

    def add_label(self, number, token):
        self.request(f"repos/{self.repo}/issues/{number}/labels", data={"labels": [LABEL]}, token=token)


# --- the run ----------------------------------------------------------------------------


def finish(summary, skipped=()):
    if skipped:
        summary += ["", "Lăsate deoparte:"] + [f"- #{p['number']}: {reason}" for p, reason in skipped]
    text = "\n".join(summary) + "\n"
    print(text)
    queue.write("GITHUB_STEP_SUMMARY", text)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="change nothing, say what would be chosen")
    args = parser.parse_args(argv)

    repo = os.environ["REPO"]
    version = os.environ.get("VERSION", "19.0")
    limit = int(os.environ.get("SHEET_LIMIT", "0"))
    quiet = datetime.timedelta(minutes=int(os.environ.get("QUIET_MINUTES", "60")))
    now = queue.parse_time(os.environ["NOW"]) if os.environ.get("NOW") else datetime.datetime.now(datetime.timezone.utc)
    github = GitHub(repo, os.environ["GITHUB_TOKEN"])
    summary = ["## Zeus: fișele de noapte", ""]

    if args.dry_run:
        pull, skipped = choose(github, github.pulls(version), repo, version, now, quiet)
        summary.append(
            f"Simulare, nu schimb nimic. Aș da lui Mentor: #{pull['number']} {pull['title']}"
            if pull
            else "Simulare: niciun PR cu fișa de completat."
        )
        return finish(summary, skipped)

    if limit <= 0:
        summary.append("Oprit pe suita asta (sheet-limit 0).")
        return finish(summary)
    window = os.environ.get("WINDOW", "20-05")
    opened = queue.window_start(now, window)
    if opened is None:
        summary.append(f"În afara ferestrei de noapte ({window}, ora României). Nu pornesc nimic.")
        return finish(summary)
    last_start = queue.window_end(opened, window) - datetime.timedelta(minutes=int(os.environ.get("SHEET_MINUTES", "120")))
    if now > last_start:
        summary.append(f"Prea târziu pentru încă o fișă: ultima pornește cel târziu la {last_start.strftime('%H:%M')}.")
        return finish(summary)
    labelers = {n.strip() for n in os.environ.get("LABELERS", "hefaistos-terrabit[bot]").split(",") if n.strip()}
    tonight = labelled_since(github.events_since(opened), opened, labelers)
    if len(tonight) >= limit:
        summary.append(f"Plafonul nopții e atins: {len(tonight)} din {limit} PR-uri date lui Mentor.")
        return finish(summary)
    active = github.active_runs(FULL)
    if active:
        summary.append(f"Mentor scrie deja o fișă ({len(active)} rulări în curs). Nu pornesc alta.")
        return finish(summary)

    pull, skipped = choose(github, github.pulls(version), repo, version, now, quiet)
    if not pull:
        summary.append("Niciun PR cu fișa de completat.")
        return finish(summary, skipped)
    github.add_label(pull["number"], os.environ["LABEL_TOKEN"])
    # The next Zeus run (one at a time) then sees Mentor busy.
    queue.wait_listed(github, FULL, int(os.environ.get("LABEL_WAIT", "60")))
    summary.append(
        f"Am pus `{LABEL}` pe #{pull['number']} {pull['title']}: Mentor îi scrie fișa "
        f"({len(tonight) + 1} din cel mult {limit} în noaptea asta). O singură încercare pe PR; merge-ul rămâne la om."
    )
    return finish(summary, skipped)


if __name__ == "__main__":
    sys.exit(main())

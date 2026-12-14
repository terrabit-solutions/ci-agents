#!/usr/bin/env python3
"""Hefaistos's gate: decide whether an issue event starts a reproduction.

    python3 -I hefaistos/gate.py

Reads the event from GITHUB_EVENT_PATH and writes to GITHUB_OUTPUT:
    run=true|false, number, module, version, manual=true|false
    notice=<file with a comment to post on the issue, when the run is refused>

A run starts on:
  - opened: an issue that already has "bug" and a version label (18.0, 19.0), opened by a
    member of the organization or by one of TRUSTED_BOTS (Tibi), at most DAILY_LIMIT a day;
  - labeled "repro": by someone with write access to the repository (a person's decision,
    so it bypasses the daily limit). Ignored right after the issue was opened with the
    label: the "opened" event of the same issue takes it;
  - workflow_dispatch with the input "issue" (its number): "Run workflow" in Actions, or
    `gh workflow run hefaistos.yml -f issue=N`. A manual start like "repro". By someone with
    write access, or by one of TRUSTED_DISPATCHERS (Zeus's queue, with the suite's token).
"no-repro" excludes the issue. The module comes from the title "[module] behaviour" and
must exist on the version branch, with the suite's .github/mentor/install.sh and
private_repos.sh (the installation the job reuses).

Environment: GITHUB_TOKEN (contents/issues/actions read), GITHUB_REPOSITORY,
GITHUB_RUN_ID, WORKFLOW_REF (the caller's github.workflow_ref), DAILY_LIMIT,
TRUSTED_BOTS and TRUSTED_DISPATCHERS (comma separated logins), VERSIONS (comma separated, in order of preference).
"""

import datetime
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GITHUB_TOKEN"]
MARKER = "<!-- hefaistos -->"


def api(path, allow_404=False):
    request = urllib.request.Request(
        "https://api.github.com/" + path.lstrip("/"),
        headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + TOKEN},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if allow_404 and error.code == 404:
            return None
        raise


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")
    for key, value in values.items():
        print(f"{key}: {value}")


def stop(reason, notice=None):
    """No run. A notice is posted on the issue only when someone expects a run."""
    print(f"Hefaistos does not start: {reason}")
    values = {"run": "false"}
    if notice:
        fd, path = tempfile.mkstemp(prefix="hefaistos-notice-", suffix=".md", dir=os.environ.get("RUNNER_TEMP"))
        with os.fdopen(fd, "w") as handle:
            handle.write(f"{MARKER}\n{notice}\n")
        values["notice"] = path
    output(**values)
    sys.exit(0)


def runs_today():
    """Reproductions started today (UTC) by this workflow: runs whose reproduce job ran."""
    workflow = os.environ["WORKFLOW_REF"].split("@")[0].rsplit("/", 1)[-1]
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    query = urllib.parse.urlencode({"event": "issues", "created": f">={today}", "per_page": 100})
    runs = api(f"repos/{REPO}/actions/workflows/{workflow}/runs?{query}")["workflow_runs"]
    count = 0
    for run in runs:
        if str(run["id"]) == os.environ["GITHUB_RUN_ID"]:
            continue
        jobs = api(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=50")["jobs"]
        for job in jobs:
            # Called jobs are named "<caller job> / <job>".
            if job["name"].rsplit(" / ", 1)[-1] == "reproduce" and job["conclusion"] != "skipped":
                count += 1
    return count


def main():
    event = json.load(open(os.environ["GITHUB_EVENT_PATH"]))
    action = event.get("action")
    sender = event["sender"]["login"]
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        action = "dispatch"
        wanted = str((event.get("inputs") or {}).get("issue") or "").strip().lstrip("#")
        if not wanted.isdigit():
            stop(f"input issue {wanted!r} is not an issue number")
        issue = api(f"repos/{REPO}/issues/{wanted}", allow_404=True)
        if not issue:
            stop(f"no issue #{wanted}")
    else:
        issue = event["issue"]
    number = issue["number"]
    # Known before any refusal: the notice is posted on this issue.
    output(number=number)
    labels = {label["name"] for label in issue.get("labels", [])}
    versions = [v.strip() for v in os.environ.get("VERSIONS", "19.0,18.0").split(",") if v.strip()]
    trusted_bots = {b.strip() for b in os.environ.get("TRUSTED_BOTS", "").split(",") if b.strip()}

    if issue.get("pull_request"):
        stop("a pull request, not an issue")
    if issue["state"] != "open":
        stop("the issue is closed")
    if "no-repro" in labels:
        stop("label no-repro")

    manual = False
    trusted_dispatchers = {b.strip() for b in os.environ.get("TRUSTED_DISPATCHERS", "").split(",") if b.strip()}
    if action == "dispatch" and sender in trusted_dispatchers:
        # Zeus's queue (zeus/queue.py) dispatches with the suite's GITHUB_TOKEN: a bot has
        # no collaborator permission; only a workflow of the suite can use that token.
        manual = True
    elif action == "dispatch":
        permission = api(f"repos/{REPO}/collaborators/{urllib.parse.quote(sender)}/permission", allow_404=True)
        if not permission or permission.get("permission") not in ("admin", "maintain", "write"):
            stop(f"{sender} has no write access")
        manual = True
    elif action == "labeled":
        if event["label"]["name"] != "repro":
            stop(f"label {event['label']['name']} does not start Hefaistos")
        created = datetime.datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))
        age = datetime.datetime.now(datetime.timezone.utc) - created
        if age.total_seconds() < 120:
            stop("label set when the issue was opened: the opened event takes it")
        permission = api(f"repos/{REPO}/collaborators/{urllib.parse.quote(sender)}/permission", allow_404=True)
        if not permission or permission.get("permission") not in ("admin", "maintain", "write"):
            stop(f"{sender} has no write access")
        manual = True
    elif action == "opened":
        author = issue["user"]["login"]
        if issue.get("author_association") not in ("OWNER", "MEMBER", "COLLABORATOR") and author not in trusted_bots:
            stop(f"{author} is neither a member nor a trusted bot")
        if "bug" not in labels:
            stop("no bug label")
    else:
        stop(f"action {action}")

    version = next((v for v in versions if v in labels), None)
    if not version:
        notice = None
        if manual:
            notice = (
                f"Hefaistos needs a version label ({', '.join(versions)}) to know which branch to "
                "reproduce on. Add it and start it again (`repro` or Run workflow)."
            )
        stop("no supported version label", notice)

    # "TEST" before the module marks a trial issue (the probe of a new rule).
    match = re.match(r"\s*(?:TEST\b[\s:-]*)?\[([a-z0-9_]+)\]", issue["title"])
    if not match:
        stop(
            "no [module] in the title",
            "Hefaistos did not start: the title must begin with `[module]` (as Tibi writes it), "
            "so it knows which module to test. Fix the title and set `repro`.",
        )
    module = match.group(1)
    ref = urllib.parse.quote(version)
    if not api(f"repos/{REPO}/contents/{module}/__manifest__.py?ref={ref}", allow_404=True):
        stop(
            f"no module {module} on {version}",
            f"Hefaistos did not start: there is no module `{module}` on `{version}`.",
        )
    for script in ("install.sh", "private_repos.sh"):
        if not api(f"repos/{REPO}/contents/.github/mentor/{script}?ref={ref}", allow_404=True):
            stop(
                f".github/mentor/{script} missing on {version}",
                f"Hefaistos did not start: `{version}` has no `.github/mentor/{script}` yet, "
                "which it uses to install the suite (as Mentor's screenshots job).",
            )

    if not manual:
        limit = int(os.environ.get("DAILY_LIMIT", "10"))
        done = runs_today()
        print(f"Reproductions today: {done} of {limit}")
        if done >= limit:
            stop(
                "daily limit reached",
                f"Hefaistos reached today's limit of {limit} automatic reproductions and did not "
                "start on this issue. Set the `repro` label to start it by hand.",
            )

    output(run="true", number=number, module=module, version=version, manual=str(manual).lower())


if __name__ == "__main__":
    main()

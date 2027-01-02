#!/usr/bin/env python3
"""Hefaistos's gate: decide whether an issue event starts a reproduction.

    python3 -I hefaistos/gate.py

Reads the event from GITHUB_EVENT_PATH and writes to GITHUB_OUTPUT:
    run=true|false, number, module, version, manual=true|false
    notice=<file with a comment to post on the issue, when the run is refused>

A run starts on:
  - opened: an issue that already has "bug" and a version label (one of VERSIONS), opened by a
    member of the organization, by someone with write access or by one of TRUSTED_BOTS (Tibi),
    at most DAILY_LIMIT a day;
  - labeled "repro": by someone with write access to the repository (a person's decision,
    so it bypasses the daily limit). Ignored right after the issue was opened with the
    label: the "opened" event of the same issue takes it;
  - workflow_dispatch with the input "issue" (its number): "Run workflow" in Actions, or
    `gh workflow run hefaistos.yml -f issue=N`. A manual start like "repro". By someone with
    write access, or by one of TRUSTED_DISPATCHERS (Zeus's queue, with the suite's token).
A repair (second stage: the fix, on the reproduction's own PR) starts on:
  - a pull request labeled "repara", by someone with write access;
  - workflow_dispatch with the input "pr", by someone with write access or by one of
    TRUSTED_DISPATCHERS (Zeus, zeus/repair.py; not while the PR needs Pacioli). Started like this it also goes ahead when another
    open PR already refers to the issue, which stops the label.
Only on an open PR of Hefaistos that still holds nothing but the test. The branch is first
brought up to date with the version branch, so what is tested is what gets published.
It also writes mode=repair, pr=<number>, head=<sha>; GITHUB_TOKEN is then the app's token.

"no-repro" excludes the issue. The module comes from the title, "[module] behaviour" or "[19.0] module: behaviour", and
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

REPAIR_LABEL = "repara"
AUTHOR = "hefaistos-terrabit[bot]"
REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GITHUB_TOKEN"]
MARKER = "<!-- hefaistos -->"
NOTICE = "<!-- hefaistos-notice -->"  # a refusal, not a try (zeus/queue.py)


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
            handle.write(f"{MARKER}\n{NOTICE}\n{notice}\n")
            # Zeus leaves the runs a notice links out of his count of failures (zeus/queue.py).
            if os.environ.get("GITHUB_RUN_ID"):
                server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
                handle.write(f"\n[Run]({server}/{REPO}/actions/runs/{os.environ['GITHUB_RUN_ID']})\n")
        values["notice"] = path
    output(**values)
    sys.exit(0)


def has_write(login):
    permission = api(f"repos/{REPO}/collaborators/{urllib.parse.quote(login)}/permission", allow_404=True)
    return bool(permission) and permission.get("permission") in ("admin", "maintain", "write")


def merge_base(branch, version):
    """Merge the version branch into the PR's branch; the HTTP status of the answer."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/merges",
        method="POST",
        data=json.dumps({"base": branch, "head": version,
                         "commit_message": f"Merge branch '{version}' into {branch}"}).encode(),
        headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + TOKEN},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def other_fixes(issue_number, pr_number):
    """Open PRs of the repository, other than this one, that refer to the issue."""
    found, page = set(), 1
    while True:
        events = api(f"repos/{REPO}/issues/{issue_number}/timeline?per_page=100&page={page}")
        for event in events:
            source = (event.get("source") or {}).get("issue") or {}
            if event.get("event") == "cross-referenced" and source.get("pull_request") \
                    and source.get("state") == "open" and source["number"] != pr_number \
                    and (source.get("repository") or {}).get("full_name") == REPO:
                found.add(source["number"])
        if len(events) < 100:
            return sorted(found)
        page += 1


def repair(event, wanted=None):
    """The gate of a repair: a PR of Hefaistos with only the reproduction test."""
    sender = event["sender"]["login"]
    if wanted is None:
        if event.get("action") != "labeled" or event["label"]["name"] != REPAIR_LABEL:
            stop("not the repair label")
        wanted = event["pull_request"]["number"]
    elif not str(wanted).isdigit():
        stop(f"input pr {wanted!r} is not a pull request number")
    by_zeus = not event.get("pull_request") and sender in {
        b.strip() for b in os.environ.get("TRUSTED_DISPATCHERS", "").split(",") if b.strip()}
    if not by_zeus and not has_write(sender):
        stop(f"{sender} has no write access")
    pr = api(f"repos/{REPO}/pulls/{wanted}", allow_404=True)
    if not pr:
        stop(f"no pull request #{wanted}")
    # The notice goes on the PR.
    output(mode="repair", pr=pr["number"], number=pr["number"])
    branch = pr["head"]["ref"]
    match = re.fullmatch(r"(\d+\.0)-repro-(\d+)", branch)
    if pr["user"]["login"] != AUTHOR or not match or (pr["head"]["repo"] or {}).get("full_name") != REPO \
            or pr["base"]["ref"] != match.group(1):
        stop("not a reproduction PR of Hefaistos",
             "Hefaistos repairs only on his own reproduction PRs (`<version>-repro-<issue>`).")
    if pr["state"] != "open":
        stop("the pull request is closed")
    if by_zeus and "needs-pacioli" in {label["name"] for label in pr.get("labels", [])}:
        stop("needs-pacioli: only a person starts this repair")
    version, number = match.group(1), int(match.group(2))
    if version not in [v.strip() for v in os.environ.get("VERSIONS", "19.0,20.0,18.0").split(",")]:
        stop(f"{version} is not a supported version")
    issue = api(f"repos/{REPO}/issues/{number}")
    if issue["state"] != "open":
        stop("the issue is closed", f"Hefaistos did not start: #{number} is already closed.")

    files = [f["filename"] for f in api(f"repos/{REPO}/pulls/{pr['number']}/files?per_page=100")]
    test = next((re.fullmatch(rf"([a-z0-9_]+)/tests/test_repro_{number}\.py", f) for f in files
                 if f.endswith(f"/tests/test_repro_{number}.py")), None)
    module = test.group(1) if test else None
    if not module or set(files) - {test.group(0), f"{module}/tests/__init__.py"}:
        stop("the PR holds more than the reproduction test",
             "Hefaistos did not start: this PR no longer holds only the reproduction test, so "
             "someone already works on the fix.")
    if event.get("pull_request"):  # by hand from Actions: the person already decided
        others = other_fixes(number, pr["number"])
        if others:
            stop(
                f"other open PRs refer to #{number}: {others}",
                f"Hefaistos did not start: #{number} is already referred to by "
                + ", ".join(f"#{n}" for n in others)
                + ". If none of them fixes it, start the repair from Actions (Run workflow, with "
                  "this PR's number).",
            )

    status = merge_base(branch, version)
    if status == 409:
        stop("merge conflict", f"Hefaistos did not start: the branch conflicts with `{version}`. Solve the conflict first.")
    if status not in (201, 204):
        stop(f"merge answered {status}",
             f"Hefaistos did not start: he could not bring the branch up to date with `{version}` "
             f"(GitHub answered {status}). Use *Update branch* and start again.")
    head = api(f"repos/{REPO}/git/ref/heads/{urllib.parse.quote(branch)}")["object"]["sha"]
    output(run="true", number=number, module=module, version=version, head=head, manual="true")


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
    if event.get("pull_request"):
        return repair(event)
    wanted_pr = str((event.get("inputs") or {}).get("pr") or "").strip().lstrip("#")
    if wanted_pr:
        return repair(event, wanted_pr)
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
    versions = [v.strip() for v in os.environ.get("VERSIONS", "19.0,20.0,18.0").split(",") if v.strip()]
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
        if not has_write(sender):
            stop(f"{sender} has no write access")
        manual = True
    elif action == "labeled":
        if event["label"]["name"] != "repro":
            stop(f"label {event['label']['name']} does not start Hefaistos")
        created = datetime.datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))
        age = datetime.datetime.now(datetime.timezone.utc) - created
        if age.total_seconds() < 120:
            stop("label set when the issue was opened: the opened event takes it")
        if not has_write(sender):
            stop(f"{sender} has no write access")
        manual = True
    elif action == "opened":
        author = issue["user"]["login"]
        # The association in the event is not enough: it can leave out a person who has access
        # (bitshop_marketplace#1642, opened by an admin). So the access itself is asked for.
        if (issue.get("author_association") not in ("OWNER", "MEMBER", "COLLABORATOR")
                and author not in trusted_bots and not has_write(author)):
            stop(f"{author} is neither a member nor a trusted bot, and has no write access")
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
    # "[module] text", "[19.0] module: text", "module: text" (as zeus/queue.py).
    match = re.match(r"\s*(?:TEST\b[\s:-]*)?(?:\[\d+\.0\]\s*)*(?:\[([a-z0-9_]+)\]|([a-z0-9]+_[a-z0-9_]+):)", issue["title"])
    if not match:
        stop(
            "no [module] in the title",
            "Hefaistos did not start: the title must begin with `[module]` (as Tibi writes it), "
            "so it knows which module to test. Fix the title and set `repro`.",
        )
    module = match.group(1) or match.group(2)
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

#!/usr/bin/env python3
"""Zeus's first task: Hefaistos's queue. No AI, the choice is mechanical.

    python3 -I zeus/queue.py              # in the workflow: dispatch at most one issue
    python3 -I zeus/queue.py --dry-run    # locally: say what it would choose, start nothing
    python3 -I zeus/queue.py --dry-run --nights 3 --per-night 3

New bug issues start Hefaistos by themselves (gate.py); the old ones never do. When
Hefaistos is idle, Zeus picks one old issue and starts it through workflow_dispatch, as
`gh workflow run hefaistos.yml -R <repo> -f issue=N`.

Idle means: no run of the Hefaistos workflow queued or in progress, and the daily limit of
automatic reproductions (counted as gate.py does: issue events of today, UTC, whose
reproduce job ran) not reached.

A candidate is an open issue (not a PR) with "bug" and the version label, a title that
begins with "[module]" (the regex of gate.py), the module present on the version branch,
no "no-repro" and not tried yet: no comment of Hefaistos with a verdict, and fewer than
MAX_TECHNICAL technical failures. Order: P1, P2, P3, then no priority; at the same priority
the oldest first.

Zeus runs when a Hefaistos run ends (workflow_run) and every 30 minutes of the night, so
the next issue starts as soon as Hefaistos is free. Only inside WINDOW (Romanian time, e.g.
"20-05": from 20:00 to 05:00), and at most NIGHT_LIMIT issues a night: the dispatches made
by DISPATCHERS since the window opened.

Environment: GITHUB_TOKEN (issues, contents, actions read on REPO), REPO (owner/name),
DISPATCH_TOKEN (actions write; only without --dry-run; the caller's GITHUB_TOKEN may
dispatch a workflow of its own repository), VERSION (default 19.0), WORKFLOW (default
hefaistos.yml), DAILY_LIMIT (default 10), WINDOW (default 20-05), NIGHT_LIMIT (default 3),
DISPATCHERS (default github-actions[bot],hefaistos-terrabit[bot]), NOW (ISO time, tests),
GITHUB_STEP_SUMMARY, GITHUB_OUTPUT.
"""

import argparse
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

RO = ZoneInfo("Europe/Bucharest")
MARKER = "<!-- hefaistos -->"
TECHNICAL = "<!-- hefaistos-technical -->"  # publish.py: the job failed, no verdict
MAX_TECHNICAL = 2
TITLE = re.compile(r"\s*(?:TEST\b[\s:-]*)?\[([a-z0-9_]+)\]")
PRIORITIES = ("P1", "P2", "P3")
ACTIVE = ("queued", "in_progress", "waiting", "requested", "pending")


# --- the choice (pure, tested) ----------------------------------------------------------


def module_of(title):
    match = TITLE.match(title or "")
    return match.group(1) if match else None


def priority(labels):
    """0 for P1, 1 for P2, 2 for P3, 3 without a priority label."""
    return next((i for i, p in enumerate(PRIORITIES) if p in labels), len(PRIORITIES))


def refusal(issue, version):
    """Why the issue is not a candidate (comments and module not looked at), or None."""
    labels = {label["name"] for label in issue.get("labels", [])}
    if issue.get("pull_request"):
        return "a pull request"
    if issue.get("state") != "open":
        return "closed"
    if "bug" not in labels:
        return "no bug label"
    if version not in labels:
        return f"no {version} label"
    if "no-repro" in labels:
        return "no-repro"
    if not module_of(issue.get("title")):
        return "no [module] in the title"
    return None


def ordered(issues):
    """P1, P2, P3, no priority; the oldest first at the same priority."""
    return sorted(
        issues,
        key=lambda i: (priority({label["name"] for label in i.get("labels", [])}), i["created_at"], i["number"]),
    )


def was_tried(bodies):
    """True when Hefaistos's comments hold a verdict, or MAX_TECHNICAL technical failures."""
    ours = [body for body in bodies if MARKER in body]
    technical = [body for body in ours if TECHNICAL in body]
    return len(ours) > len(technical) or len(technical) >= MAX_TECHNICAL


def choose(issues, version, tried, module_exists, limit=1):
    """The first `limit` candidates in order, with the reasons the others were left out.

    tried(issue) -> True when Hefaistos already tried it (was_tried);
    module_exists(module) -> True when the module is on the version branch.
    Both are called only on issues that passed the cheap checks, in order, until `limit`.
    """
    chosen, skipped = [], []
    for issue in ordered(issues):
        reason = refusal(issue, version)
        if not reason and tried(issue):
            reason = "already tried by Hefaistos"
        if not reason and not module_exists(module_of(issue["title"])):
            reason = f"no module {module_of(issue['title'])} on {version}"
        if reason:
            skipped.append((issue, reason))
            continue
        chosen.append(issue)
        if len(chosen) >= limit:
            break
    return chosen, skipped


def label_of(issue):
    rank = priority({label["name"] for label in issue.get("labels", [])})
    return PRIORITIES[rank] if rank < len(PRIORITIES) else "fără prioritate"


def window_start(now, window):
    """When the window that holds now opened (aware), or None outside it. window: "20-05"."""
    start, end = (int(h) for h in window.split("-"))
    local = now.astimezone(RO)
    opened = local.replace(hour=start, minute=0, second=0, microsecond=0)
    if start > end:  # over midnight
        if local.hour >= start:
            return opened
        if local.hour < end:
            return opened - datetime.timedelta(days=1)
        return None
    return opened if start <= local.hour < end else None


def dispatched_since(runs, since, dispatchers):
    """Runs started by Zeus (a workflow_dispatch by one of the dispatchers) since the time."""
    return [
        r
        for r in runs
        if r.get("event") == "workflow_dispatch"
        and (r.get("triggering_actor") or r.get("actor") or {}).get("login") in dispatchers
        and datetime.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= since
    ]


# --- GitHub -----------------------------------------------------------------------------


class GitHub:
    def __init__(self, repo, token):
        self.repo = repo
        self.token = token

    def request(self, path, data=None, token=None, allow_404=False):
        request = urllib.request.Request(
            "https://api.github.com/" + path.lstrip("/"),
            data=json.dumps(data).encode() if data is not None else None,
            method="POST" if data is not None else "GET",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + (token or self.token),
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read()
                return json.loads(body) if body else None
        except urllib.error.HTTPError as error:
            if allow_404 and error.code == 404:
                return None
            raise

    def pages(self, path, key=None):
        page = 1
        while True:
            sep = "&" if "?" in path else "?"
            data = self.request(f"{path}{sep}per_page=100&page={page}")
            items = data[key] if key else data
            yield from items
            if len(items) < 100:
                return
            page += 1

    def issues(self, version):
        query = urllib.parse.urlencode({"state": "open", "labels": f"bug,{version}"})
        return list(self.pages(f"repos/{self.repo}/issues?{query}"))

    def tried(self, issue):
        if not issue.get("comments"):
            return False
        return was_tried([c.get("body") or "" for c in self.pages(f"repos/{self.repo}/issues/{issue['number']}/comments")])

    def module_exists(self, module, version):
        ref = urllib.parse.quote(version)
        return bool(self.request(f"repos/{self.repo}/contents/{module}/__manifest__.py?ref={ref}", allow_404=True))

    def active_runs(self, workflow):
        runs = []
        for status in ACTIVE:
            data = self.request(f"repos/{self.repo}/actions/workflows/{workflow}/runs?status={status}&per_page=100")
            runs += data["workflow_runs"]
        return runs

    def runs_since(self, workflow, since):
        query = urllib.parse.urlencode({"created": f">={since.astimezone(datetime.timezone.utc).isoformat()[:19]}Z"})
        return list(self.pages(f"repos/{self.repo}/actions/workflows/{workflow}/runs?{query}", key="workflow_runs"))

    def runs_today(self, workflow):
        """As gate.py: today's (UTC) issue-event runs whose reproduce job ran."""
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        query = urllib.parse.urlencode({"event": "issues", "created": f">={today}", "per_page": 100})
        count = 0
        for run in self.request(f"repos/{self.repo}/actions/workflows/{workflow}/runs?{query}")["workflow_runs"]:
            for job in self.request(f"repos/{self.repo}/actions/runs/{run['id']}/jobs?per_page=50")["jobs"]:
                if job["name"].rsplit(" / ", 1)[-1] == "reproduce" and job["conclusion"] != "skipped":
                    count += 1
        return count

    def dispatch(self, workflow, ref, number, token):
        self.request(
            f"repos/{self.repo}/actions/workflows/{workflow}/dispatches",
            data={"ref": ref, "inputs": {"issue": str(number)}},
            token=token,
        )


# --- the run ----------------------------------------------------------------------------


def wait_listed(github, workflow, seconds):
    """Until the dispatched run is listed: the next Zeus run (one at a time) then sees it busy."""
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not github.active_runs(workflow):
        time.sleep(5)


def write(name, text):
    path = os.environ.get(name)
    if path:
        with open(path, "a") as handle:
            handle.write(text)


def line(issue):
    return f"#{issue['number']} {label_of(issue)}, deschis pe {issue['created_at'][:10]}: {issue['title']}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="start nothing, say what would be chosen")
    parser.add_argument("--nights", type=int, default=1, help="dry run: how many nights to simulate")
    parser.add_argument("--per-night", type=int, default=3, help="dry run: issues per night")
    args = parser.parse_args(argv)

    repo = os.environ["REPO"]
    version = os.environ.get("VERSION", "19.0")
    workflow = os.environ.get("WORKFLOW", "hefaistos.yml")
    limit = int(os.environ.get("DAILY_LIMIT", "10"))
    github = GitHub(repo, os.environ["GITHUB_TOKEN"])
    modules = {}

    def module_exists(module):
        if module not in modules:
            modules[module] = github.module_exists(module, version)
        return modules[module]

    summary = ["## Zeus: coada lui Hefaistos", ""]

    if args.dry_run:
        wanted = args.nights * args.per_night
        chosen, skipped = choose(github.issues(version), version, github.tried, module_exists, limit=wanted)
        summary.append(f"Simulare pe `{repo}` ({version}), fără să pornească nimic: {args.per_night} pe noapte.")
        for night in range(args.nights):
            summary += ["", f"**Noaptea {night + 1}**"]
            part = chosen[night * args.per_night:(night + 1) * args.per_night]
            summary += [f"- {line(i)}" for i in part] or ["- nimic: coada e goală"]
        if skipped:
            summary += ["", "Lăsate deoparte:"] + [f"- #{i['number']}: {reason}" for i, reason in skipped]
        print("\n".join(summary))
        return 0

    now = datetime.datetime.fromisoformat(os.environ["NOW"]) if os.environ.get("NOW") else datetime.datetime.now(datetime.timezone.utc)
    window = os.environ.get("WINDOW", "20-05")
    opened = window_start(now, window)
    if opened is None:
        summary.append(f"În afara ferestrei de noapte ({window}, ora României). Nu pornesc nimic.")
        return finish(summary, number="")
    night_limit = int(os.environ.get("NIGHT_LIMIT", "3"))
    dispatchers = {d.strip() for d in os.environ.get("DISPATCHERS", "github-actions[bot],hefaistos-terrabit[bot]").split(",") if d.strip()}
    tonight = dispatched_since(github.runs_since(workflow, opened), opened, dispatchers)
    if len(tonight) >= night_limit:
        summary.append(f"Plafonul nopții e atins: {len(tonight)} din {night_limit} issue-uri date lui Hefaistos de la {opened.strftime('%H:%M')}. Nu pornesc nimic.")
        return finish(summary, number="")

    active = github.active_runs(workflow)
    if active:
        summary.append(
            f"Hefaistos lucrează ({len(active)} rulări în curs: "
            + ", ".join(f"[{r['id']}]({r['html_url']})" for r in active)
            + "). Nu pornesc nimic."
        )
        return finish(summary, number="")
    done = github.runs_today(workflow)
    if done >= limit:
        summary.append(f"Plafonul zilnic e atins: {done} din {limit} reproduceri automate azi (UTC). Nu pornesc nimic.")
        return finish(summary, number="")

    chosen, skipped = choose(github.issues(version), version, github.tried, module_exists, limit=1)
    if not chosen:
        summary.append("Coada e goală: niciun issue de încercat.")
        return finish(summary, number="", skipped=skipped)
    issue = chosen[0]
    github.dispatch(workflow, os.environ.get("REF", version), issue["number"], os.environ["DISPATCH_TOKEN"])
    wait_listed(github, workflow, int(os.environ.get("DISPATCH_WAIT", "60")))
    summary += [
        f"Hefaistos stă degeaba ({done} din {limit} reproduceri automate azi, {len(tonight) + 1} din {night_limit} în noaptea asta). Pornesc:",
        "",
        f"- {line(issue)}",
        "",
        f"De ce: primul candidat în ordinea P1, P2, P3, apoi cel mai vechi; modulul `{module_of(issue['title'])}` "
        f"există pe {version}, Hefaistos nu l-a mai încercat.",
    ]
    return finish(summary, number=issue["number"], skipped=skipped)


def finish(summary, number, skipped=()):
    if skipped:
        summary += ["", "Lăsate deoparte înaintea lui:"] + [f"- #{i['number']}: {reason}" for i, reason in skipped]
    text = "\n".join(summary) + "\n"
    print(text)
    write("GITHUB_STEP_SUMMARY", text)
    write("GITHUB_OUTPUT", f"issue={number}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

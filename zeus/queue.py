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
no "no-repro" and no comment with Hefaistos's marker (never tried). Order: P1, P2, P3,
then no priority; at the same priority the oldest first.

Environment: GITHUB_TOKEN (issues, contents, actions read on REPO), REPO (owner/name),
DISPATCH_TOKEN (actions write; only without --dry-run), VERSION (default 19.0),
WORKFLOW (default hefaistos.yml), DAILY_LIMIT (default 10), GITHUB_STEP_SUMMARY, GITHUB_OUTPUT.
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

MARKER = "<!-- hefaistos -->"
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


def choose(issues, version, tried, module_exists, limit=1):
    """The first `limit` candidates in order, with the reasons the others were left out.

    tried(issue) -> True when Hefaistos already commented on it;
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
        return any(MARKER in (c.get("body") or "") for c in self.pages(f"repos/{self.repo}/issues/{issue['number']}/comments"))

    def module_exists(self, module, version):
        ref = urllib.parse.quote(version)
        return bool(self.request(f"repos/{self.repo}/contents/{module}/__manifest__.py?ref={ref}", allow_404=True))

    def active_runs(self, workflow):
        runs = []
        for status in ACTIVE:
            data = self.request(f"repos/{self.repo}/actions/workflows/{workflow}/runs?status={status}&per_page=100")
            runs += data["workflow_runs"]
        return runs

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
    summary += [
        f"Hefaistos stă degeaba ({done} din {limit} reproduceri automate azi). Pornesc:",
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

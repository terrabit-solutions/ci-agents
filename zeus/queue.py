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
names the module first, "[module]" or "[19.0] module:" (the regex of gate.py), the module present on the version branch,
no "no-repro" and not tried yet: no comment of Hefaistos with a verdict, and fewer than
MAX_TECHNICAL technical failures. Order: P1, P2, P3, then no priority; at the same priority
the oldest first.

Zeus runs when a Hefaistos run ends (workflow_run) and every 30 minutes of the night, so
the next issue starts as soon as Hefaistos is free. Only inside WINDOW (Romanian time, e.g.
"20-05": from 20:00 to 05:00). The time decides how many issues a night gets: the last one
starts RUN_MINUTES (the longest a reproduction may take) before the window closes. It stops
earlier when:
- the last MAX_FAILURES reproductions it started tonight left no verdict (the server or the
  Claude subscription is down, the others would fail the same way);
- OPEN_LIMIT reproduction PRs wait open, more than people get to read;
- NIGHT_LIMIT is reached, a safety net: the dispatches made by DISPATCHERS since the window
  opened.
An issue whose reproduction failed technically tonight is left for another night.

Environment: GITHUB_TOKEN (issues, pull requests, contents, actions read on REPO), REPO (owner/name),
DISPATCH_TOKEN (actions write; only without --dry-run; the caller's GITHUB_TOKEN may
dispatch a workflow of its own repository), VERSION (default 19.0), WORKFLOW (default
hefaistos.yml), DAILY_LIMIT (default 30), WINDOW (default 20-05), RUN_MINUTES (default 90), NIGHT_LIMIT
(default 45), OPEN_LIMIT (default 16),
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
MAX_FAILURES = 2  # in a row, tonight: Zeus stops until the next night
# "[module] text", "[19.0] module: text", "module: text" (as gate.py).
TITLE = re.compile(r"\s*(?:TEST\b[\s:-]*)?(?:\[\d+\.0\]\s*)?(?:\[([a-z0-9_]+)\]|([a-z0-9]+_[a-z0-9_]+):)")
PRIORITIES = ("P1", "P2", "P3")
ACTIVE = ("queued", "in_progress", "waiting", "requested", "pending")


# --- the choice (pure, tested) ----------------------------------------------------------


def module_of(title):
    match = TITLE.match(title or "")
    return (match.group(1) or match.group(2)) if match else None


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


def choose(issues, version, tried, module_exists, limit=1, failed=()):
    """The first `limit` candidates in order, with the reasons the others were left out.

    tried(issue) -> True when Hefaistos already tried it (was_tried);
    module_exists(module) -> True when the module is on the version branch.
    failed: numbers of the issues that failed technically tonight.
    Both functions are called only on issues that passed the cheap checks, in order, until `limit`.
    """
    chosen, skipped = [], []
    for issue in ordered(issues):
        reason = refusal(issue, version)
        if not reason and issue["number"] in failed:
            reason = "failed technically tonight, left for another night"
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


def window_end(opened, window):
    """When the window that opened at `opened` closes."""
    start, end = (int(h) for h in window.split("-"))
    return (opened + datetime.timedelta(days=1 if start > end else 0)).replace(hour=end)


def parse_time(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def failures_in_a_row(runs, comments):
    """How many of the latest finished runs left no verdict, counted back from the last one.

    A verdict is a comment of Hefaistos that links the run and is not a technical failure.
    """
    verdicts = [c["body"] for c in comments if MARKER in (c.get("body") or "") and TECHNICAL not in c["body"]]
    count = 0
    for run in sorted(runs, key=lambda r: r["created_at"], reverse=True):
        if run.get("status") != "completed":
            continue
        if any(re.search(rf"/actions/runs/{run['id']}\b", body) for body in verdicts):
            break
        count += 1
    return count


def failed_issues(comments, since):
    """Numbers of the issues with a technical failure written since the time."""
    return {
        int(c["issue_url"].rsplit("/", 1)[-1])
        for c in comments
        if MARKER in (c.get("body") or "") and TECHNICAL in c["body"] and parse_time(c["created_at"]) >= since
    }


def dispatched_since(runs, since, dispatchers):
    """Runs started by Zeus (a workflow_dispatch by one of the dispatchers) since the time."""
    return [
        r
        for r in runs
        if r.get("event") == "workflow_dispatch"
        and (r.get("triggering_actor") or r.get("actor") or {}).get("login") in dispatchers
        and parse_time(r["created_at"]) >= since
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

    def comments_since(self, since):
        """The comments of all issues and PRs of the repository changed since the time."""
        query = urllib.parse.urlencode({"since": f"{since.astimezone(datetime.timezone.utc).isoformat()[:19]}Z"})
        return list(self.pages(f"repos/{self.repo}/issues/comments?{query}"))

    def open_reproductions(self, version):
        """The open reproduction PRs: the branch is <version>-repro-<issue>."""
        branch = re.compile(rf"{re.escape(version)}-repro-\d+")
        return [p for p in self.pages(f"repos/{self.repo}/pulls?state=open") if branch.fullmatch(p["head"]["ref"])]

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
    parser.add_argument("--per-night", type=int, default=15, help="dry run: issues per night")
    args = parser.parse_args(argv)

    repo = os.environ["REPO"]
    version = os.environ.get("VERSION", "19.0")
    workflow = os.environ.get("WORKFLOW", "hefaistos.yml")
    limit = int(os.environ.get("DAILY_LIMIT", "30"))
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
    last_start = window_end(opened, window) - datetime.timedelta(minutes=int(os.environ.get("RUN_MINUTES", "90")))
    if now > last_start:
        summary.append(
            f"Prea târziu pentru încă o reproducere: ultima pornește cel târziu la {last_start.strftime('%H:%M')}, "
            "ca să se termine până la închiderea ferestrei. Nu pornesc nimic."
        )
        return finish(summary, number="")
    night_limit = int(os.environ.get("NIGHT_LIMIT", "45"))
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

    comments = github.comments_since(opened)
    failures = failures_in_a_row(tonight, comments)
    if failures >= MAX_FAILURES:
        summary.append(
            f"Ultimele {failures} reproduceri din noaptea asta s-au încheiat fără verdict (eșec tehnic). "
            "Mă opresc până la noapte: de verificat serverul și abonamentul Claude."
        )
        return finish(summary, number="")
    open_limit = int(os.environ.get("OPEN_LIMIT", "16"))
    waiting = github.open_reproductions(version)
    if len(waiting) >= open_limit:
        summary.append(
            f"{len(waiting)} PR-uri de reproducere așteaptă deschise (limita e {open_limit}): "
            + ", ".join(f"#{p['number']}" for p in waiting)
            + ". Nu pornesc altele până nu le citește cineva."
        )
        return finish(summary, number="")

    chosen, skipped = choose(
        github.issues(version), version, github.tried, module_exists, limit=1, failed=failed_issues(comments, opened)
    )
    if not chosen:
        summary.append("Coada e goală: niciun issue de încercat.")
        return finish(summary, number="", skipped=skipped)
    issue = chosen[0]
    github.dispatch(workflow, os.environ.get("REF", version), issue["number"], os.environ["DISPATCH_TOKEN"])
    wait_listed(github, workflow, int(os.environ.get("DISPATCH_WAIT", "60")))
    summary += [
        f"Hefaistos stă degeaba ({done} din {limit} reproduceri automate azi, {len(tonight) + 1} din cel mult {night_limit} în noaptea asta, {len(waiting)} PR-uri de reproducere deschise). Pornesc:",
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

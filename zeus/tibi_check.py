#!/usr/bin/env python3
"""Zeus's second task: has Tibi gone through every ticket, and what is left? No AI.

    python3 -I zeus/tibi_check.py            # in the workflow: summary, and the issue when needed
    python3 -I zeus/tibi_check.py --dry-run  # locally: only print the report

Three checks, once a day after Tibi's last run:

1. New tickets. Every New ticket of the helpdesk work list created on or after START and
   older than two scheduled "noi" runs is one of:
     analysed  - an [IRIS:ANALIZA] note in its chatter ([TIBI:ANALIZA] on older tickets);
     skipped   - in Tibi's seen.txt without a note (opened by the team, taken by a consultant);
     missed    - neither: the alarm.
   At the "simulare" level Tibi writes no notes: seen.txt alone counts.
2. Runs. Today's runs of tibi.yml against the slots the VPS cron starts (Mon-Fri, Romanian
   time: "revizuire" at 06:00, "noi" at :05 and :35 from 08:05 to 17:35): missing slots and
   failed runs. With TIBI_ENABLED not "true" no scheduled run does anything: said first.
3. What is left. helpdesk_stale_tickets (as Tibi's review reads it) whose last Tibi review is
   missing or older than REVIEW_DAYS working days: the review's backlog. And
   helpdesk_followup_tickets: answers due from us, follow-ups and closings due.
4. The project tasks (tasks_check.py): the customer follows most of them too. Open tasks
   with nobody responsible, with a customer's message unanswered, left in a first stage, or
   past their deadline. Skipped with TASKS=false.
5. The load (load_check.py): for each colleague the open tickets and tasks, what the agents
   handed over and the hours in timesheets; for each agent the handoffs of the register and
   the runs of its workflows. Only figures: it never flags. Skipped with LOAD=false.

The report goes to the run summary. With something to flag, also as a comment on one open
issue of REPO ("Zeus: verificarea lui Tibi", found by its marker), created when missing.
Zeus never restarts Tibi and never writes to the helpdesk: the MCP tools it calls only read.

Env: MCP_URL, MCP_KEY, GITHUB_TOKEN (actions read, issues write on REPO), REPO, WORKFLOW
(default tibi.yml), START (YYYY-MM-DD; default 4 days ago, as tibi.yml), SEEN_FILE,
TIBI_ENABLED, TIBI_LEVEL, REVIEW_DAYS (default 5), NOW (ISO time, for a rerun of a past day),
TASKS (default true) and the TASK_* of tasks_check.py, LOAD (default true) and the LOAD_* of
load_check.py.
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import load_check  # noqa: E402
import tasks_check  # noqa: E402

RO = ZoneInfo("Europe/Bucharest")
UTC = datetime.timezone.utc
MARKER = "<!-- zeus-tibi -->"
ISSUE_TITLE = "Zeus: verificarea lui Tibi"
NOTE = re.compile(r"\[(?:TIBI|IRIS):([A-Z]+)\]")
FAILED = ("failure", "cancelled", "timed_out", "startup_failure", "action_required")
# A slot's run starts within this many minutes of the cron line (the dispatch is immediate).
SLOT_WINDOW = 20


# --- parsing the MCP answers (pure, tested) ---------------------------------------------


def rows(text):
    """The ticket lines of a list tool: cells of the lines that begin with #id."""
    out = []
    for line in (text or "").splitlines():
        cells = [c.strip() for c in line.split("|")]
        if cells and re.fullmatch(r"#\d+", cells[0]):
            cells[0] = int(cells[0][1:])
            out.append(cells)
    return out


def digests(text):
    """id -> {"created": aware UTC datetime or None, "notes": set of TIBI note kinds}."""
    out = {}
    for block in (text or "").split("\n\n=====\n\n"):
        head = re.match(r"#(\d+) ", block)
        if not head:
            continue
        created = re.search(r"Created: (\d{4}-\d\d-\d\d \d\d:\d\d)", block)
        out[int(head.group(1))] = {
            "created": datetime.datetime.strptime(created.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            if created
            else None,
            "notes": set(NOTE.findall(block)),
        }
    return out


def working_days(start, end):
    """Mon-Fri days after start up to end (as the helpdesk counts idle days)."""
    days, day = 0, start
    while day < end:
        day += datetime.timedelta(days=1)
        if day.weekday() < 5:
            days += 1
    return days


# --- the checks (pure, tested) ----------------------------------------------------------


def new_tickets(work, info, seen, noi_runs, start, level):
    """Classify the New tickets: returns (analysed, skipped, missed, waiting) lists of ids.

    noi_runs: start times (aware) of the scheduled "noi" runs; a ticket is due once two of
    them started after it was created (the first may have begun while it was being written).
    """
    analysed, skipped, missed, waiting = [], [], [], []
    for cells in work:
        if len(cells) < 8 or cells[1] != "New" or cells[6] < start:
            continue
        number = cells[0]
        ticket = info.get(number) or {"created": None, "notes": set()}
        if "ANALIZA" in ticket["notes"] or (level == "simulare" and number in seen):
            analysed.append(number)
        elif number in seen:
            skipped.append(number)
        elif ticket["created"] and sum(1 for run in noi_runs if run > ticket["created"]) < 2:
            waiting.append(number)
        else:
            missed.append(number)
    return analysed, skipped, missed, waiting


def slots(day, now):
    """The (time, task) the VPS cron starts on a Romanian day, up to now (aware)."""
    if day.weekday() >= 5:
        return []
    out = [(datetime.datetime.combine(day, datetime.time(6, 0), RO), "revizuire")]
    for hour in range(8, 18):
        for minute in (5, 35):
            out.append((datetime.datetime.combine(day, datetime.time(hour, minute), RO), "noi"))
    return [(time, task) for time, task in out if time + datetime.timedelta(minutes=SLOT_WINDOW) <= now]


def check_runs(runs, day, now):
    """Missing slots and failed runs of the day. runs: dicts with created (aware), conclusion, url, event."""
    scheduled = [r for r in runs if r["event"] == "workflow_dispatch"]
    missing = []
    for time, task in slots(day, now):
        end = time + datetime.timedelta(minutes=SLOT_WINDOW)
        if not any(time <= r["created"] < end for r in scheduled):
            missing.append((time, task))
    failed = [r for r in runs if r["conclusion"] in FAILED]
    return missing, failed


def noi_times(runs):
    """Start times of the runs that fall in a "noi" slot (minute 5-24 or 35-54, 08-17 RO)."""
    out = []
    for run in runs:
        local = run["created"].astimezone(RO)
        if run["event"] == "workflow_dispatch" and local.weekday() < 5 and 8 <= local.hour <= 17:
            if 5 <= local.minute < 5 + SLOT_WINDOW or 35 <= local.minute < 35 + SLOT_WINDOW:
                out.append(run["created"])
    return out


def review_backlog(stale, today, review_days):
    """Stale tickets Tibi's review has not reached: (id, idle days, last review) tuples."""
    out = []
    for cells in stale:
        if len(cells) < 11:
            continue
        # From the end: a title may hold a "|".
        review = cells[-1].split(":", 1)[-1].strip()
        idle = re.search(r"\d+", cells[-2])
        if review in ("", "-") or working_days(datetime.date.fromisoformat(review), today) > review_days:
            out.append((cells[0], int(idle.group()) if idle else 0, review or "-"))
    return out


def followups(rows_):
    """(id, due) of helpdesk_followup_tickets, answers due from us first (the tool's order)."""
    return [(cells[0], cells[-1]) for cells in rows_ if len(cells) >= 12]


# --- I/O --------------------------------------------------------------------------------


def mcp(tool, **arguments):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    request = urllib.request.Request(
        os.environ["MCP_URL"],
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": "Bearer " + os.environ["MCP_KEY"],
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    answer = json.loads(urllib.request.urlopen(request, timeout=120).read())
    text = answer["result"]["content"][0]["text"]
    try:
        return json.loads(text).get("result") or ""
    except ValueError:
        return text


def github(path, data=None, method=None):
    request = urllib.request.Request(
        "https://api.github.com/" + path.lstrip("/"),
        data=json.dumps(data).encode() if data is not None else None,
        method=method or ("POST" if data is not None else "GET"),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read()
        return json.loads(body) if body else None


def workflow_runs(repo, workflow, since):
    """Runs of the workflow created since the date (UTC), as dicts with an aware `created`."""
    out, page = [], 1
    while True:
        query = urllib.parse.urlencode({"created": f">={since.isoformat()}", "per_page": 100, "page": page})
        batch = github(f"repos/{repo}/actions/workflows/{workflow}/runs?{query}")["workflow_runs"]
        for run in batch:
            out.append(
                {
                    "created": datetime.datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")),
                    "conclusion": run["conclusion"],
                    "event": run["event"],
                    "url": run["html_url"],
                }
            )
        if len(batch) < 100:
            return out
        page += 1


def post_issue(repo, text):
    issues = github(f"repos/{repo}/issues?state=open&per_page=100")
    issue = next((i for i in issues if not i.get("pull_request") and MARKER in (i.get("body") or "")), None)
    if not issue:
        body = (
            f"{MARKER}\nZeus verifică în fiecare zi lucrătoare dacă Tibi a trecut prin toate tichetele "
            "și ce a rămas de rezolvat. Un comentariu nou doar în zilele cu ceva de semnalat. "
            "Închideți issue-ul oricând: Zeus deschide altul la următoarea problemă."
        )
        issue = github(f"repos/{repo}/issues", {"title": ISSUE_TITLE, "body": body})
    github(f"repos/{repo}/issues/{issue['number']}/comments", {"body": f"{MARKER}\n{text}"})
    return issue["html_url"]


def write(name, text):
    path = os.environ.get(name)
    if path:
        with open(path, "a") as handle:
            handle.write(text)


# --- the report -------------------------------------------------------------------------


def ids(numbers):
    return ", ".join(f"#{n}" for n in numbers) or "niciunul"


def report(now, enabled, level, start, new, runs_found, backlog, due, errors, tasks=None, load=None):
    """(markdown, flagged)."""
    day = now.astimezone(RO).date()
    lines = [f"## Zeus: verificarea lui Tibi, {day.strftime('%d.%m.%Y')}", ""]
    flagged = bool(errors)
    if enabled != "true":
        lines += [f"**Tibi e oprit** (`TIBI_ENABLED` = `{enabled or '-'}`): rulările programate nu fac nimic.", ""]
        flagged = True
    lines.append(f"Nivel: `{level}`. Tichete New de la {start}.")
    if new is not None:
        analysed, skipped, missed, waiting = new
        lines += [
            "",
            "**1. Tichetele noi**",
            f"- analizate: {len(analysed)}",
            f"- sărite intenționat (văzute, fără notă): {len(skipped)} {ids(skipped) if skipped else ''}".rstrip(),
            f"- **ratate** (nici văzute, nici notă, după două rulări): {ids(missed)}",
            f"- încă în așteptarea a două rulări: {ids(waiting)}",
        ]
        flagged |= bool(missed)
    if runs_found is not None:
        missing, failed = runs_found
        lines += ["", "**2. Rulările de azi**"]
        if not missing and not failed:
            lines.append("- toate sloturile au rulat, niciuna n-a picat")
        lines += [f"- slot lipsă: {t.strftime('%H:%M')} ({task})" for t, task in missing]
        lines += [
            f"- [{r['conclusion']}]({r['url']}) la {r['created'].astimezone(RO).strftime('%H:%M')}" for r in failed
        ]
        flagged |= bool(missing or failed)
    if backlog is not None:
        lines += ["", "**3. Ce a rămas de rezolvat**"]
        lines.append(
            f"- stau pe loc fără revizuire Tibi recentă: {len(backlog)}"
            + (" (" + ", ".join(f"#{n} {idle} zile, revizuit {rev}" for n, idle, rev in backlog[:15]) + ")" if backlog else "")
        )
        groups = {}
        for number, why in due or []:
            groups.setdefault(why.split(" (")[0], []).append(number)
        names = {"answer due from us": "clientul așteaptă răspuns de la noi", "follow-up due": "reamintire de trimis",
                 "close due": "de închis (reamintire fără răspuns)"}
        for why, numbers in groups.items():
            lines.append(f"- {names.get(why, why)}: {ids(numbers)}")
        flagged |= bool(backlog) or "answer due from us" in groups
    if tasks is not None:
        task_lines, task_flagged = tasks
        lines += ["", "**4. Taskurile din proiecte**"] + task_lines
        flagged |= task_flagged
    if load is not None:
        lines += ["", "**5. Încărcarea**"] + load
    if errors:
        lines += ["", "**Nu s-a putut citi:**"] + [f"- {e}" for e in errors]
    return "\n".join(lines) + "\n", flagged


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="only print the report, post nothing")
    args = parser.parse_args(argv)

    now = datetime.datetime.fromisoformat(os.environ["NOW"]) if os.environ.get("NOW") else datetime.datetime.now(UTC)
    today = now.astimezone(RO).date()
    start = os.environ.get("START") or (now.date() - datetime.timedelta(days=4)).isoformat()
    level = os.environ.get("TIBI_LEVEL") or "simulare"
    enabled = os.environ.get("TIBI_ENABLED", "")
    repo = os.environ["REPO"]
    workflow = os.environ.get("WORKFLOW", "tibi.yml")
    review_days = int(os.environ.get("REVIEW_DAYS", "5"))
    seen_file = os.environ.get("SEEN_FILE", ".tibi-state/seen.txt")
    seen = {int(x) for x in re.findall(r"\d+", open(seen_file).read())} if os.path.exists(seen_file) else set()
    errors = []

    runs = None
    try:
        runs = workflow_runs(repo, workflow, datetime.date.fromisoformat(start))
    except (urllib.error.URLError, KeyError, ValueError) as error:
        errors.append(f"rulările {workflow}: {str(error)[:150]}")

    new = None
    try:
        work = rows(mcp("helpdesk_work_tickets", limit=200))
        candidates = [c[0] for c in work if len(c) >= 8 and c[1] == "New" and c[6] >= start]
        info = digests(mcp("helpdesk_ticket_digest", ids=candidates, messages=100, max_chars=60)) if candidates else {}
        if runs is not None:
            new = new_tickets(work, info, seen, noi_times(runs), start, level)
    except Exception as error:  # noqa: BLE001 - the report says what could not be read
        errors.append(f"tichetele New: {str(error).splitlines()[0][:150]}")

    runs_found = None
    if runs is not None:
        start_of_day = datetime.datetime.combine(today, datetime.time(0), RO)
        runs_found = check_runs([r for r in runs if r["created"] >= start_of_day], today, now)

    backlog = due = None
    try:
        backlog = review_backlog(rows(mcp("helpdesk_stale_tickets", limit=200)), today, review_days)
        due = followups(rows(mcp("helpdesk_followup_tickets", limit=200)))
    except Exception as error:  # noqa: BLE001
        errors.append(f"tichetele care stau pe loc: {str(error).splitlines()[0][:150]}")

    tasks, kept = None, {}
    if os.environ.get("TASKS", "true") == "true":
        try:
            tasks = tasks_check.collect(now, keep=kept)
        except Exception as error:  # noqa: BLE001
            errors.append(f"taskurile din proiecte: {str(error).splitlines()[0][:150]}")

    # only figures: what it cannot read is said in its own lines, never as an error of the report
    load = load_check.collect(now, kept.get("waiting")) if os.environ.get("LOAD", "true") == "true" else None

    text, flagged = report(now, enabled, level, start, new, runs_found, backlog, due, errors, tasks, load)
    if not flagged:
        text += "\nNimic de semnalat: niciun comentariu pe issue.\n"
    elif not args.dry_run:
        text += f"\nSemnalat pe {post_issue(repo, text)}\n"
    print(text)
    write("GITHUB_STEP_SUMMARY", text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

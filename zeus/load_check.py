#!/usr/bin/env python3
"""Zeus's daily check, section 5: how loaded each colleague and each agent is. No AI.

Called by tibi_check.py; it only reads, and it never flags the report: the figures are
for whoever plans the work, not an alarm.

People, from Odoo through MCP (four grouped readings, no record is read one by one):
  tickets  - open helpdesk tickets (stage not folded) by the user responsible;
  tasks    - open project tasks (as tasks_check.py counts them) by each user responsible;
  waiting  - of those tasks, the ones where a customer waits (given by tasks_check.py);
  handed   - what the agents handed over to the person and is not done (terrabit.zeus.handoff);
  hours    - hours in timesheets of the last LOAD_DAYS days, up to today, without time off
             (a leave is a timesheet line too, often dated in the future).

The month, by colleague: the hours of the month against the timesheets and the estimates.
  available - working days of the month (Mon-Fri) x the hours of a day of the person, less
              the time off of the month, public holidays included. The hours of a day are
              those of the person's public holiday lines, else LOAD_DAY_HOURS;
  so far    - the same, up to today;
  worked    - hours in timesheets of the month up to today, without time off;
  estimated - allocated hours of the person's open tasks and open tickets (the ticket has
              the field of the task, from terrabit_timesheet_extension), and what is left.
  A task or a ticket without allocated hours counts as zero: the section says how many of
  the open ones have an estimate.

Agents, from two places:
  the handoff register of Odoo (terrabit.zeus.handoff): received and done in the last
  LOAD_DAYS days, waiting now, the average minutes of work the register holds (the row "user" is what
  the agents handed to people);
  GitHub Actions: the runs of each workflow of LOAD_REPOS in the last LOAD_DAYS days, how
  many failed and the minutes from start to end of the runs.

What an agent costs in tokens is not here: no run leaves it where it can be read.

Env (all optional): LOAD_DAYS (default 7), LOAD_REPOS (comma separated owner/name, default
REPO), LOAD_TOKEN (a token that reads the Actions of LOAD_REPOS, default GITHUB_TOKEN),
LOAD_DAY_HOURS (default 8).
"""

import datetime
import json
import os
import urllib.parse
import urllib.request

import tasks_check

OPEN_TICKETS = [["stage_id.fold", "=", False]]
FAILED = ("failure", "cancelled", "timed_out", "startup_failure")
NOBODY = "fără responsabil"


# --- pure ---------------------------------------------------------------------------------


def who(value):
    """(id, name) of a grouped value of MCP: [{"id", "name"}], [id, name] or nothing."""
    if not value:
        return 0, NOBODY
    first = value[0]
    if isinstance(first, dict):
        return first.get("id") or 0, first.get("name") or "?"
    return first, str(value[1]) if len(value) > 1 else str(first)


def totals(groups, field, number="__count", names=None):
    """{user id: number} of the groups of one aggregate; the names go into `names`."""
    out = {}
    for group in groups or []:
        ident, name = who(group.get(field))
        if names is not None:
            names[ident] = name
        out[ident] = out.get(ident, 0) + (group.get(number) or 0)
    return out


def people(names, tickets, tasks, hours, handed, waiting):
    """Rows (name, tickets, tasks, waiting, handed, hours), the most loaded first.

    Every argument but the first is {user id: number}. A person with nothing open and no
    hours is left out, and so is the row of what nobody has (id 0).
    """
    idents = (set(tickets) | set(tasks) | set(hours) | set(handed) | set(waiting)) - {0}
    rows = [
        (names.get(i) or f"#{i}", tickets.get(i, 0), tasks.get(i, 0), waiting.get(i, 0), handed.get(i, 0), round(hours.get(i, 0), 1))
        for i in idents
    ]
    rows = [row for row in rows if any(row[1:])]
    return sorted(rows, key=lambda row: (-(row[1] + row[2]), row[0]))


def weekdays(start, end):
    """Mon-Fri days from start to end, both included."""
    return sum((start + datetime.timedelta(days=n)).weekday() < 5 for n in range((end - start).days + 1))


def month(names, today, holidays, off, off_so_far, worked, estimated, left, day_hours=8.0):
    """Rows (name, available, so far, worked, percent or None, estimated, left) of the month.

    `holidays` is {user id: (hours, lines)} of the public holidays of the month: hours a
    line is the length of the person's day. The rest are {user id: hours}.
    """
    first = today.replace(day=1)
    last = (first + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
    rows = []
    for ident in (set(worked) | set(off) | set(estimated)) - {0}:
        hours, count = holidays.get(ident) or (0, 0)
        day = hours / count if count and hours else day_hours
        available = max(weekdays(first, last) * day - off.get(ident, 0), 0)
        so_far = max(weekdays(first, today) * day - off_so_far.get(ident, 0), 0)
        done = worked.get(ident, 0)
        if not (done or estimated.get(ident) or ident in worked):
            continue
        rows.append((names.get(ident) or f"#{ident}", round(available), round(so_far), round(done, 1),
                     round(100 * done / so_far) if so_far else None, round(estimated.get(ident, 0), 1), round(left.get(ident, 0), 1)))
    return sorted(rows, key=lambda row: (-row[3], row[0]))


def plus(first, second):
    """The sum of two {user id: number}."""
    return {i: first.get(i, 0) + second.get(i, 0) for i in set(first) | set(second)}


def register(recent, open_now):
    """Rows (agent, received, done, waiting, average duration or None) of the handoff register."""
    agents = {}
    for group in recent or []:
        row = agents.setdefault(group.get("to_agent") or "?", {"received": 0, "done": 0, "waiting": 0, "sum": 0.0, "timed": 0})
        count = group.get("__count") or 0
        row["received"] += count
        if group.get("state") == "done":
            row["done"] += count
            if group.get("duration:avg"):
                row["sum"] += group["duration:avg"] * count
                row["timed"] += count
    for group in open_now or []:
        row = agents.setdefault(group.get("to_agent") or "?", {"received": 0, "done": 0, "waiting": 0, "sum": 0.0, "timed": 0})
        row["waiting"] += group.get("__count") or 0
    return [
        (name, row["received"], row["done"], row["waiting"], round(row["sum"] / row["timed"], 2) if row["timed"] else None)
        for name, row in sorted(agents.items())
    ]


def moment(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def workflows(runs):
    """Rows (workflow, runs, failed, minutes) of the runs of one repository, the busiest first."""
    found = {}
    for run in runs:
        row = found.setdefault(run.get("name") or "?", [0, 0, 0.0])
        row[0] += 1
        row[1] += run.get("conclusion") in FAILED
        start, end = moment(run.get("run_started_at") or run.get("created_at")), moment(run.get("updated_at"))
        if start and end and run.get("status") == "completed" and end > start:
            row[2] += (end - start).total_seconds() / 60
    return sorted(((name, n, failed, round(minutes)) for name, (n, failed, minutes) in found.items()), key=lambda r: (-r[3], r[0]))


def number(value):
    return f"{value:g}".replace(".", ",")


def section(rows, agents, repos, days, unread=(), months=None, estimates=None):
    """The markdown lines of the section. `estimates` is (open tasks with one, open tasks,
    open tickets with one or None when they could not be read, open tickets)."""
    lines = [f"Ultimele {days} zile pentru ore, predări și rulări; restul, starea de acum.", ""]
    if rows is not None:
        lines += ["| Coleg | Tichete | Taskuri | cu client în așteptare | Predări de la agenți | Ore pontate |", "|---|---|---|---|---|---|"]
        lines += [f"| {name} | {t} | {k} | {w} | {h} | {number(hours)} |" for name, t, k, w, h, hours in rows]
        lines.append("")
    if months is not None:
        lines += ["| Luna, pe coleg | Ore disponibile în lună | până azi | Pontate | % din disponibil | Estimate pe taskuri și tichete | din care rămase |",
                  "|---|---|---|---|---|---|---|"]
        lines += [
            f"| {name} | {a} | {s} | {number(w)} | {str(p) + ' %' if p is not None else '-'} | {number(e)} | {number(rest)} |"
            for name, a, s, w, p, e, rest in months
        ]
        if estimates:
            tickets = f" Tichete deschise cu ore estimate: {estimates[2]} din {estimates[3]}." if estimates[2] is not None else ""
            lines.append(f"Taskuri deschise cu ore estimate: {estimates[0]} din {estimates[1]}.{tickets}")
        lines.append("")
    if agents is not None:
        lines += ["| Agent (registrul de predări) | Primite | Terminate | În așteptare acum | Durată medie (min) |", "|---|---|---|---|---|"]
        lines += [f"| {'către colegi' if name == 'user' else name} | {r} | {d} | {w} | {number(avg) if avg is not None else '-'} |" for name, r, d, w, avg in agents]
        lines.append("")
    for repo, found in repos or []:
        lines += [f"| Rulări în `{repo}` | Rulări | Eșuate | Minute |", "|---|---|---|---|"]
        lines += [f"| {name} | {n} | {failed} | {minutes} |" for name, n, failed, minutes in found]
        lines.append("")
    lines += [f"- nu s-a putut citi: {what}" for what in unread]
    return lines[:-1] if lines and not lines[-1] else lines


# --- I/O ----------------------------------------------------------------------------------


def runs_of(repo, since, token):
    """Every run of the repository created since the date (UTC)."""
    out, page = [], 1
    while True:
        query = urllib.parse.urlencode({"created": f">={since.isoformat()}", "per_page": 100, "page": page})
        request = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/actions/runs?{query}",
            headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + token, "X-GitHub-Api-Version": "2022-11-28"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            batch = json.loads(response.read())["workflow_runs"]
        out += batch
        if len(batch) < 100 or page == 10:
            return out
        page += 1


def collect(now, waiting=None, call=None, runs_of=runs_of):
    """The lines of the section. `waiting` is {user id: tasks where a customer waits}."""
    call = call or tasks_check.call
    env = os.environ
    days = int(env.get("LOAD_DAYS", "7"))
    today = now.date()
    since = today - datetime.timedelta(days=days - 1)
    unread = []

    def read(what, **arguments):
        try:
            return call("aggregate", **arguments)
        except Exception as error:  # noqa: BLE001 - the section says what could not be read
            unread.append(f"{what}: {str(error).splitlines()[0][:120]}")
            return None

    tickets = read("tichetele", model="helpdesk.ticket", domain=OPEN_TICKETS, groupby=["user_id"], aggregates=["__count"])
    tasks = read("taskurile", model="project.task", domain=tasks_check.OPEN, groupby=["user_ids"], aggregates=["__count"])
    hours = read(
        "orele pontate", model="account.analytic.line", groupby=["user_id"], aggregates=["unit_amount:sum"],
        domain=[["date", ">=", since.isoformat()], ["date", "<=", today.isoformat()], ["project_id", "!=", False],
                ["holiday_id", "=", False], ["global_leave_id", "=", False]],
    )
    handed = read("predările către colegi", model="terrabit.zeus.handoff", groupby=["to_user_id"], aggregates=["__count"],
                  domain=[["state", "!=", "done"], ["to_user_id", "!=", False]])
    rows = None
    if tickets is not None or tasks is not None:
        names = {}
        rows = people(names, totals(tickets, "user_id", names=names), totals(tasks, "user_ids", names=names),
                      totals(hours, "user_id", "unit_amount:sum", names), totals(handed, "to_user_id", names=names), waiting or {})

    first = today.replace(day=1)
    last = (first + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
    in_month = [["date", ">=", first.isoformat()], ["date", "<=", last.isoformat()], ["project_id", "!=", False]]
    so_far = [["date", ">=", first.isoformat()], ["date", "<=", today.isoformat()], ["project_id", "!=", False]]
    is_off = ["|", ["holiday_id", "!=", False], ["global_leave_id", "!=", False]]
    lines_of = {"model": "account.analytic.line", "groupby": ["user_id"]}
    holidays = read("sărbătorile lunii", **lines_of, aggregates=["unit_amount:sum", "__count"], domain=in_month + [["global_leave_id", "!=", False]])
    off = read("timpul liber al lunii", **lines_of, aggregates=["unit_amount:sum"], domain=in_month + is_off)
    off_so_far = read("timpul liber până azi", **lines_of, aggregates=["unit_amount:sum"], domain=so_far + is_off)
    worked = read("pontajul lunii", **lines_of, aggregates=["unit_amount:sum"],
                  domain=so_far + [["holiday_id", "=", False], ["global_leave_id", "=", False]])
    estimated = read("estimările taskurilor", model="project.task", domain=tasks_check.OPEN, groupby=["user_ids"],
                     aggregates=["allocated_hours:sum", "remaining_hours:sum", "__count"])
    with_estimate = read("taskurile cu estimare", model="project.task", groupby=["project_id"], aggregates=["__count"],
                         domain=tasks_check.OPEN + [["allocated_hours", ">", 0]])
    every = read("taskurile deschise", model="project.task", groupby=["project_id"], aggregates=["__count"], domain=tasks_check.OPEN)
    on_tickets = read("estimările tichetelor", model="helpdesk.ticket", domain=OPEN_TICKETS, groupby=["user_id"],
                      aggregates=["allocated_hours:sum", "remaining_hours:sum", "__count"])
    tickets_with = read("tichetele cu estimare", model="helpdesk.ticket", groupby=["team_id"], aggregates=["__count"],
                        domain=OPEN_TICKETS + [["allocated_hours", ">", 0]])
    months = estimates = None
    if worked is not None and off is not None:
        names = {}
        hours = totals(holidays, "user_id", "unit_amount:sum", names)
        counts = totals(holidays, "user_id")
        months = month(
            names, today, {i: (hours[i], counts.get(i, 0)) for i in hours}, totals(off, "user_id", "unit_amount:sum", names),
            totals(off_so_far, "user_id", "unit_amount:sum", names), totals(worked, "user_id", "unit_amount:sum", names),
            plus(totals(estimated, "user_ids", "allocated_hours:sum", names), totals(on_tickets, "user_id", "allocated_hours:sum", names)),
            plus(totals(estimated, "user_ids", "remaining_hours:sum", names), totals(on_tickets, "user_id", "remaining_hours:sum", names)),
            float(env.get("LOAD_DAY_HOURS", "8")),
        )
    if with_estimate is not None and every is not None:
        estimates = (sum(g.get("__count") or 0 for g in with_estimate), sum(g.get("__count") or 0 for g in every),
                     sum(g.get("__count") or 0 for g in tickets_with) if tickets_with is not None else None,
                     sum(g.get("__count") or 0 for g in tickets or []))

    recent = read("registrul de predări", model="terrabit.zeus.handoff", groupby=["to_agent", "state"],
                  aggregates=["__count", "duration:avg"], domain=[["create_date", ">=", f"{since.isoformat()} 00:00:00"]])
    open_now = read("predările în așteptare", model="terrabit.zeus.handoff", groupby=["to_agent"], aggregates=["__count"],
                    domain=[["state", "!=", "done"]])
    agents = register(recent, open_now) if recent is not None else None

    repos = []
    token = env.get("LOAD_TOKEN") or env.get("GITHUB_TOKEN", "")
    for repo in [r.strip() for r in (env.get("LOAD_REPOS") or env.get("REPO", "")).split(",") if r.strip()]:
        try:
            repos.append((repo, workflows(runs_of(repo, since, token))))
        except Exception as error:  # noqa: BLE001
            unread.append(f"rulările din `{repo}`: {str(error)[:120]}")
    return section(rows, agents, repos, days, unread, months, estimates)

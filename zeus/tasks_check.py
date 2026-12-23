#!/usr/bin/env python3
"""Zeus's daily look at the project tasks, next to the tickets. No AI, read only.

A task is not internal work: on most of them the customer follows and writes. Four lists of
the open tasks (state not done or cancelled, in a project, stage not folded):

  unassigned  - nobody is responsible;
  waiting     - the last message of the conversation (subtype Discussions, what the customer
                sees) is from somebody outside the team and is REPLY_DAYS working days old or
                more: the customer waits for us;
  idle        - still in a first stage (NEW_STAGES) NEW_DAYS days after it got there;
  overdue     - the deadline has passed.

A task that has been in a list for OLD_DAYS or more is an abandoned one, not today's work:
it is only counted ("and 10 older than 60 days") and does not flag the report, so the same
old tasks do not bury what is new. For the unassigned ones the age is that of their stage.

The team is the internal users (res.users with share = False), by the name of their contact,
as the chatter gives the author. Called by tibi_check.py, which adds the section to its report.

The connection needs read on project.task, project.task.type and res.users and the chatter
of project.task in its MCP policy. That policy limits the calls of a user per minute, and
Tibi and the people share the user: the chatter of the tasks is read with a pause between
calls (TASK_PACE seconds), and a refusal (429) is waited out as long as its Retry-After says.

Env (all optional): TASK_REPLY_DAYS (default 2), TASK_NEW_DAYS (7), TASK_NEW_STAGES (comma
separated, default New), TASK_OLD_DAYS (60), TASK_LIMIT (open tasks read, default 300),
TASK_PACE (default 1.5).
"""

import datetime
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

OPEN = [["state", "not in", ["1_done", "1_canceled"]], ["project_id", "!=", False], ["stage_id.fold", "=", False]]
FIELDS = ["name", "project_id", "stage_id", "user_ids", "partner_id", "date_deadline", "date_last_stage_update"]
TALK = "Discussions"
SHOWN = 15
RETRIES = 4


# --- pure, tested -----------------------------------------------------------------------


def moment(text):
    """An Odoo datetime or date ("2026-12-10 06:55:02", UTC) as an aware datetime, or None."""
    if not text:
        return None
    value = datetime.datetime.fromisoformat(str(text)[:19])
    return value.replace(tzinfo=datetime.timezone.utc)


def working_days(start, end):
    """Mon-Fri days after start up to end, as tibi_check counts them."""
    days, day = 0, start
    while day < end:
        day += datetime.timedelta(days=1)
        if day.weekday() < 5:
            days += 1
    return days


def team_names(users):
    """How the chatter names the people of the team: the display name of their contact."""
    return {u["partner_id"][1] for u in users if u.get("partner_id")}


def waiting_since(messages, team):
    """When the customer wrote last without an answer from the team (messages newest first)."""
    for message in messages:
        if message.get("subtype") != TALK or message.get("visibility") != "public":
            continue
        return None if message.get("author") in team else moment(message.get("date"))
    return None


def label(task):
    project = (task.get("project_id") or [0, "-"])[1]
    return f"#{task['id']} {(task.get('name') or '').strip()[:60]} ({project})"


def lists(tasks, chats, team, now, reply_days=2, new_days=7, new_stages=("New",)):
    """{"unassigned", "waiting", "idle", "overdue"}: lists of (task, days), the longest first."""
    today = now.date()
    out = {"unassigned": [], "waiting": [], "idle": [], "overdue": []}
    for task in tasks:
        moved = moment(task.get("date_last_stage_update"))
        if not task.get("user_ids"):
            out["unassigned"].append((task, (today - moved.date()).days if moved else 0))
        since = waiting_since(chats.get(task["id"]) or [], team)
        if since and working_days(since.date(), today) >= reply_days:
            out["waiting"].append((task, working_days(since.date(), today)))
        stage = (task.get("stage_id") or [0, ""])[1]
        if moved and stage in new_stages and (today - moved.date()).days >= new_days:
            out["idle"].append((task, (today - moved.date()).days))
        deadline = moment(task.get("date_deadline"))
        if deadline and deadline < now:
            out["overdue"].append((task, (today - deadline.date()).days))
    for rows in out.values():
        rows.sort(key=lambda row: (-row[1], row[0]["id"]))
    return out


def section(found, base="", reply_days=2, new_days=7, old_days=60):
    """(markdown lines, flagged): flagged when a customer waits or a task has nobody, and
    that task is not an old one (old_days or more in its list)."""
    fresh = {key: [row for row in rows if row[1] < old_days] for key, rows in found.items()}

    def line(title, key, unit):
        rows, old = fresh[key], len(found[key]) - len(fresh[key])
        shown = ", ".join(
            (f"[{label(t)}]({base}/web#id={t['id']}&model=project.task&view_type=form)" if base else label(t))
            + (f" {days} {unit}" if unit else "")
            for t, days in rows[:SHOWN]
        )
        more = f" și încă {len(rows) - SHOWN}" if len(rows) > SHOWN else ""
        older = f"; și {old} mai vechi de {old_days} de zile" if old else ""
        return f"- {title}: {len(rows)}" + (f" ({shown}{more})" if rows else "") + older

    lines = [
        line(f"**clientul așteaptă răspuns** de cel puțin {reply_days} zile lucrătoare", "waiting", "zile"),
        line("fără responsabil", "unassigned", ""),
        line(f"în stadiul de început de cel puțin {new_days} zile", "idle", "zile"),
        line("cu termenul depășit", "overdue", "zile"),
    ]
    return lines, bool(fresh["waiting"] or fresh["unassigned"])


# --- I/O --------------------------------------------------------------------------------


def sleep(seconds):
    time.sleep(seconds)


def call(tool, **arguments):
    """A reading tool of the MCP connection, its JSON answer parsed. An error of the tool is raised."""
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
    for attempt in range(RETRIES + 1):
        try:
            answer = json.loads(urllib.request.urlopen(request, timeout=120).read())
            break
        except urllib.error.HTTPError as error:
            # the per-minute limit of the policy: wait as long as the server says, then ask again
            if error.code != 429 or attempt == RETRIES:
                raise
            wait = error.headers.get("Retry-After") or "60"
            sleep(min(int(wait) if wait.isdigit() else 60, 90) + 1)
    result = answer.get("result") or {}
    text = (result.get("content") or [{}])[0].get("text", "")
    if answer.get("error") or result.get("isError"):
        raise RuntimeError(str(answer.get("error") or text)[:200])
    return json.loads(text)


def collect(now, call=call, pause=sleep, keep=None):
    """(markdown lines, flagged) of the section, read through MCP.

    `keep`, a dict, gets "waiting": {user id: tasks of the user where a customer waits},
    without the old ones, for the load section of the report.
    """
    env = os.environ
    reply_days, new_days = int(env.get("TASK_REPLY_DAYS", "2")), int(env.get("TASK_NEW_DAYS", "7"))
    old_days = int(env.get("TASK_OLD_DAYS", "60"))
    stages = tuple(s.strip() for s in env.get("TASK_NEW_STAGES", "New").split(",") if s.strip())
    limit = int(env.get("TASK_LIMIT", "300"))
    pace = float(env.get("TASK_PACE", "1.5"))
    team = team_names(call("search", model="res.users", domain=[["share", "=", False]], fields=["partner_id"], limit=500)["records"])
    # the server caps the records of one call (80 on terrabit.ro), so the tasks are read in pages
    tasks, total = [], 0
    while len(tasks) < limit:
        answer = call("search", model="project.task", domain=OPEN, fields=FIELDS, limit=limit - len(tasks), offset=len(tasks), order="id")
        tasks += answer["records"]
        total = answer.get("total") or len(tasks)
        if not answer["records"] or len(tasks) >= total:
            break
    chats = {}
    for task in tasks:
        if task.get("partner_id"):
            pause(pace)
            chats[task["id"]] = call("read_chatter", model="project.task", record_id=task["id"], limit=20).get("messages") or []
    url = urllib.parse.urlsplit(env.get("MCP_URL", ""))
    base = f"{url.scheme}://{url.netloc}" if url.netloc else ""
    found = lists(tasks, chats, team, now, reply_days, new_days, stages)
    if keep is not None:
        keep["waiting"] = {}
        for task, days in found["waiting"]:
            for user in (task.get("user_ids") or []) if days < old_days else []:
                keep["waiting"][user] = keep["waiting"].get(user, 0) + 1
    lines, flagged = section(found, base, reply_days, new_days, old_days)
    if total > len(tasks):
        lines.append(f"- citite doar primele {len(tasks)} din {total} taskuri deschise (`TASK_LIMIT`)")
    return [f"Taskuri deschise: {total}."] + lines, flagged

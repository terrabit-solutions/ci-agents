#!/usr/bin/env python3
"""Zeus keeps Tibi and Hermes going until they have nothing left to do. No AI.

    python3 -I zeus/watch.py tibi     [--dry-run]
    python3 -I zeus/watch.py hermes   [--dry-run]

Each runs in the agent's own repository, so the caller's GITHUB_TOKEN (actions: write) may
dispatch the agent's workflow: a workflow_dispatch is the one event that token may start.

tibi   - when a run of tibi.yml ends. The VPS cron starts Tibi every 30 minutes and Tibi
         stops at MAXIM tickets: New tickets created since START that are not in seen.txt
         are left for the next slot. If some are left, Tibi is enabled, inside its window
         (Mon-Fri 08-18, Romanian time) and idle, Zeus starts it again at once
         (task=noi, programat=true: TIBI_ENABLED and TIBI_LEVEL still apply). It does not
         when the tickets left are the same ones it started Tibi on last time (Tibi made
         no progress on them: a person looks), nor past TIBI_LIMIT restarts a day.
         Customer replies: Odoo (terrabit_zeus_events) dispatches this workflow with
         EVENT=ticket-reply and TICKETS, the open tickets a customer answered on. They wait
         in REPLIES_FILE until Tibi is free, then go to Tibi's review (task=revizuire with
         those tickets, at most REPLIES_PER_RUN), after the New tickets. They are written
         there before anything else and leave only once GitHub accepted the start, so a
         failed run loses none: the next one takes them. EVENT=ticket-new
         only wakes Zeus: it counts the New tickets itself.
hermes - every 20 minutes. When a suite branch Hermes follows got a commit after the start
         of Hermes's last real run (successful, or failed on some customer repositories), that commit is at least SETTLE minutes old (merges
         come in bursts) and the last run is at least GAP minutes old (each push rebuilds
         the customers' dev branches on odoo.sh), Zeus starts Hermes (dry_run=false).
         Only with HERMES_ENABLED=true, as its schedule.

Env: GITHUB_TOKEN, REPO (the agent's repository), STATE_FILE (tibi: the tickets of the last
restart), and per agent: MCP_URL, MCP_KEY, START, SEEN_FILE, TIBI_ENABLED, TIBI_LIMIT
(default 10) | READ_TOKEN (contents read on the suites), SUITES (owner/repo, comma
separated), BRANCHES (default 18.0,19.0), HERMES_ENABLED, SETTLE (default 15), GAP
(default 60). NOW (ISO time) for tests. Writes the summary to GITHUB_STEP_SUMMARY.
"""

import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

RO = ZoneInfo("Europe/Bucharest")
UTC = datetime.timezone.utc
ACTIVE = ("queued", "in_progress", "waiting", "requested", "pending")
ZEUS = "github-actions[bot]"


def parse_time(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


# --- the decisions (pure, tested) -------------------------------------------------------


def tibi_window(now):
    local = now.astimezone(RO)
    return local.weekday() < 5 and 8 <= local.hour < 18


def tibi_left(work_text, seen, start):
    """New tickets created since start that Tibi has not seen, as precheck.py counts them."""
    left = set()
    for line in (work_text or "").splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) >= 8 and cells[1] == "New" and re.fullmatch(r"#\d+", cells[0]) and cells[6] >= start:
            left.add(int(cells[0][1:]))
    return left - seen


def tibi_open(work_text):
    """Ids of the open tickets past New in the work list (where a customer reply matters)."""
    out = set()
    for line in (work_text or "").splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) >= 8 and re.fullmatch(r"#\d+", cells[0]) and cells[1] != "New":
            out.add(int(cells[0][1:]))
    return out


def tibi_next(now, enabled, active, left, last, replies, restarts_today, limit, per_run=5):
    """(task: "noi" | "revizuire" | None, tickets, reason): New tickets first, then replies."""
    go, reason = tibi_decide(now, enabled, active, left, last, restarts_today, limit)
    if go:
        return "noi", sorted(left), reason
    blocked = not left or left == last  # nothing New for Tibi: the replies may go
    if not replies:
        return None, [], reason
    if not blocked or enabled != "true" or not tibi_window(now) or active:
        return None, [], f"{reason}; răspunsurile clienților așteaptă: {ids(replies)}"
    if restarts_today >= limit:
        return None, [], f"plafonul zilnic de reporniri e atins ({restarts_today} din {limit}); răspunsurile clienților așteaptă: {ids(replies)}"
    tickets = sorted(replies)[:per_run]
    return "revizuire", tickets, f"clienții au răspuns pe {ids(tickets)}"


def tibi_decide(now, enabled, active, left, last, restarts_today, limit):
    """(dispatch: bool, reason)."""
    if enabled != "true":
        return False, "Tibi e oprit (`TIBI_ENABLED` nu e `true`)"
    if not tibi_window(now):
        return False, "în afara ferestrei lui Tibi (L–V 08–18, ora României)"
    if active:
        return False, "Tibi lucrează deja"
    if not left:
        return False, "Tibi a trecut prin toate tichetele noi: nu mai are nimic de făcut"
    if left == last:
        return False, f"aceleași tichete ca la ultima repornire ({ids(left)}): Tibi nu a avansat pe ele, trebuie să se uite un om"
    if restarts_today >= limit:
        return False, f"plafonul zilnic de reporniri e atins ({restarts_today} din {limit})"
    return True, f"au rămas {len(left)} tichete nevăzute ({ids(left)})"


def hermes_decide(now, enabled, active, last_success, heads, settle, gap):
    """(dispatch: bool, reason). heads: {"owner/repo@branch": commit time (aware)}."""
    if enabled != "true":
        return False, "Hermes e oprit (`HERMES_ENABLED` nu e `true`)"
    if active:
        return False, "Hermes lucrează deja"
    since = last_success or datetime.datetime.min.replace(tzinfo=UTC)
    new = {name: when for name, when in heads.items() if when > since}
    if not new:
        return False, "nimic nou în suite de la ultima rulare: Hermes nu mai are nimic de făcut"
    newest = max(new.values())
    if now - newest < datetime.timedelta(minutes=settle):
        return False, f"commit nou acum {int((now - newest).total_seconds() // 60)} minute: aștept să se adune ({settle} minute)"
    if last_success and now - last_success < datetime.timedelta(minutes=gap):
        return False, f"ultima rulare a fost acum {int((now - last_success).total_seconds() // 60)} minute (cel puțin {gap} între rulări)"
    return True, "noutăți în " + ", ".join(sorted(new))


def ids(numbers):
    return ", ".join(f"#{n}" for n in sorted(numbers)) or "niciunul"


# --- I/O --------------------------------------------------------------------------------


def request(url, token=None, data=None):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 method="POST" if data is not None else "GET", headers=headers)
    with urllib.request.urlopen(req, timeout=60) as response:
        body = response.read()
        return json.loads(body) if body else None


def gh(path, data=None, token=None):
    return request("https://api.github.com/" + path.lstrip("/"), token or os.environ["GITHUB_TOKEN"], data)


def active_runs(repo, workflow):
    return [r for status in ACTIVE for r in gh(f"repos/{repo}/actions/workflows/{workflow}/runs?status={status}&per_page=50")["workflow_runs"]]


def dispatch(repo, workflow, ref, inputs, wait=60):
    gh(f"repos/{repo}/actions/workflows/{workflow}/dispatches", {"ref": ref, "inputs": inputs})
    deadline = time.monotonic() + wait
    try:
        while time.monotonic() < deadline and not active_runs(repo, workflow):
            time.sleep(5)
    except OSError as error:  # the start was accepted: not being able to watch it is no failure
        print(f"{workflow} started, but its runs cannot be read: {error}", file=sys.stderr)


def mcp(tool, **arguments):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    req = urllib.request.Request(
        os.environ["MCP_URL"],
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": "Bearer " + os.environ["MCP_KEY"],
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    text = json.loads(urllib.request.urlopen(req, timeout=120).read())["result"]["content"][0]["text"]
    try:
        return json.loads(text).get("result") or ""
    except ValueError:
        return text


def output(line):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as handle:
            handle.write(line + "\n")


def read_ids(path):
    return {int(x) for x in re.findall(r"\d+", open(path).read())} if path and os.path.exists(path) else set()


# --- the agents -------------------------------------------------------------------------


def write_ids(path, numbers):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as handle:
        handle.write("".join(f"{n}\n" for n in sorted(numbers)))


def run_tibi(now, dry_run):
    repo = os.environ["REPO"]
    start = os.environ.get("START") or (now.date() - datetime.timedelta(days=4)).isoformat()
    replies_file = os.environ.get("REPLIES_FILE", ".zeus-state/replies.txt")
    waiting = read_ids(replies_file)
    if os.environ.get("EVENT") == "ticket-reply":
        waiting |= {int(x) for x in re.findall(r"\d+", os.environ.get("TICKETS", ""))}
        # Odoo sends a reply once: keep it before any call that may fail (Odoo, GitHub).
        if not dry_run:
            write_ids(replies_file, waiting)
            output("state=true")
    work = mcp("helpdesk_work_tickets", limit=200)
    left = tibi_left(work, read_ids(os.environ.get("SEEN_FILE")), start)
    state = os.environ.get("STATE_FILE", ".zeus-state/tibi.txt")
    last = read_ids(state)
    # A ticket closed or back to New in the meantime needs no review any more.
    replies = waiting & tibi_open(work)
    midnight = datetime.datetime.combine(now.astimezone(RO).date(), datetime.time(0), RO).astimezone(UTC)
    query = urllib.parse.urlencode({"created": f">={midnight.isoformat()[:19]}Z", "event": "workflow_dispatch", "per_page": 100})
    runs = gh(f"repos/{repo}/actions/workflows/tibi.yml/runs?{query}")["workflow_runs"]
    restarts = sum(1 for r in runs if (r.get("triggering_actor") or {}).get("login") == ZEUS)
    limit = int(os.environ.get("TIBI_LIMIT", "10"))
    task, tickets, reason = tibi_next(
        now, os.environ.get("TIBI_ENABLED", ""), active_runs(repo, "tibi.yml"), left, last, replies, restarts, limit,
        int(os.environ.get("REPLIES_PER_RUN", "5")),
    )
    event = os.environ.get("EVENT") or "sfârșitul unei rulări"
    lines = [
        "## Zeus: veghea lui Tibi",
        "",
        f"Trezit de: {event}. Tichete New nevăzute de la {start}: {ids(left)}. Răspunsuri de revizuit: {ids(replies)}.",
        "",
    ]
    if task and not dry_run:
        if task == "noi":
            dispatch(repo, "tibi.yml", "main", {"task": "noi", "programat": "true"})
            write_ids(state, left)
        else:
            dispatch(repo, "tibi.yml", "main", {"task": "revizuire", "tickets": ",".join(map(str, tickets)), "programat": "true"})
            replies -= set(tickets)
        lines.append(f"Îl pornesc pe Tibi ({task}): {reason}. Reporniri azi: {restarts + 1} din {limit}.")
    elif task:
        lines.append(f"Simulare: l-aș porni pe Tibi ({task}), {reason}.")
    else:
        lines.append(f"Nu pornesc nimic: {reason}.")
    if not dry_run and (task or replies != read_ids(replies_file)):
        write_ids(replies_file, replies)
        output("state=true")
    return lines


def run_hermes(now, dry_run):
    repo = os.environ["REPO"]
    branches = [b.strip() for b in os.environ.get("BRANCHES", "18.0,19.0").split(",") if b.strip()]
    heads, missing = {}, []
    for suite in [s.strip() for s in os.environ.get("SUITES", "").split(",") if s.strip()]:
        for branch in branches:
            try:
                commit = gh(f"repos/{suite}/commits/{urllib.parse.quote(branch)}", token=os.environ.get("READ_TOKEN") or None)
                heads[f"{suite}@{branch}"] = parse_time(commit["commit"]["committer"]["date"])
            except urllib.error.HTTPError as error:
                if error.code not in (404, 422):  # a suite without that branch
                    missing.append(f"{suite}@{branch}: HTTP {error.code}")
    runs = gh(f"repos/{repo}/actions/workflows/hermes.yml/runs?status=completed&per_page=30")["workflow_runs"]
    # A dry run updates nothing: only real runs count (the schedule, or a dispatch by Zeus).
    # "failure" counts too: hermes_sync.py exits 1 when one customer repository fails, after
    # updating all the others (14.12: "31 actualizate, 1 la zi, 2 erori").
    real = [
        r
        for r in runs
        if r["conclusion"] in ("success", "failure")
        and (r["event"] == "schedule" or (r.get("triggering_actor") or {}).get("login") == ZEUS)
    ]
    last = max((parse_time(r["run_started_at"] or r["created_at"]) for r in real), default=None)
    settle, gap = int(os.environ.get("SETTLE", "15")), int(os.environ.get("GAP", "60"))
    go, reason = hermes_decide(now, os.environ.get("HERMES_ENABLED", ""), active_runs(repo, "hermes.yml"), last, heads, settle, gap)
    lines = ["## Zeus: veghea lui Hermes", "", f"Ultima rulare: {last.astimezone(RO).strftime('%d.%m %H:%M') if last else '-'}.", ""]
    if go and not dry_run:
        dispatch(repo, "hermes.yml", "main", {"dry_run": "false"})
        lines.append(f"Îl pornesc pe Hermes: {reason}.")
        output("dispatched=true")
    elif go:
        lines.append(f"Simulare: l-aș porni pe Hermes, {reason}.")
    else:
        lines.append(f"Nu pornesc nimic: {reason}.")
    if missing:
        lines += ["", "Nu s-au putut citi: " + "; ".join(missing)]
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("agent", choices=["tibi", "hermes"])
    parser.add_argument("--dry-run", action="store_true", help="start nothing, say what would be done")
    args = parser.parse_args(argv)
    now = parse_time(os.environ["NOW"]) if os.environ.get("NOW") else datetime.datetime.now(UTC)
    lines = (run_tibi if args.agent == "tibi" else run_hermes)(now, args.dry_run)
    text = "\n".join(lines) + "\n"
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as handle:
            handle.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

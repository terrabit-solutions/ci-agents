#!/usr/bin/env python3
"""Anunță omul responsabil când un PR al agenților are nevoie de o decizie umană.

Rulează după fiecare workflow terminat pe un PR, în același job cu `decide.py`. Fără AI.
Responsabilul e cel al bug-ului: issue-ul legat de PR (ultimul `Fixes #N` din descriere care nu
e într-un rând citat cu `>`, altfel numărul din numele ramurii `19.0-repro-N`) și asignatul lui;
dacă n-are asignat, autorul issue-ului, dacă e om din organizație (`author_association` MEMBER,
OWNER sau COLLABORATOR); la urmă, utilizatorul din `FALLBACK_USER`.

Un PR are nevoie de om când, pe ultimul commit:

- `needs-pacioli`: decizie contabilă (o dată pe PR);
- verificările au picat pe un PR de reparație (`[FIX]`; un `[REPRO]` pică din construcție);
- verificările n-au ajuns să ruleze: fiecare job picat a murit la `Set up job` sau fără niciun pas,
  deci pe runner, nu din codul PR-ului. Anunțul merge la `FALLBACK_USER`, nu la responsabilul
  bug-ului, fără cerere de review și fără asignare;
- e gata de unit (Argus și Mentor curați, verificări trecute) și n-are `automerge`: omul
  hotărăște (riscul `risk-high`/`risk-low` și `wip`/draft se trec în mesaj).

Mesajul e un comentariu cu @mențiune (GitHub trimite notificarea) plus cerere de review și
asignare, ca PR-ul să apară în listele omului. „Bug-ul e al tău” se spune doar când responsabilul
vine din issue-ul legat, nu când e `FALLBACK_USER`. Fiecare motiv se spune o dată pe commit:
comentariul poartă un marcaj ascuns și un motiv deja spus nu se repetă.

Folosire: python3 notify.py <owner/repo> <număr PR> [<număr PR> ...]
Mediu: READ_TOKEN (citire), NOTIFY_TOKEN (comentariu, review, asignare; implicit READ_TOKEN; în
workflow e un token al aplicației Argus doar cu `pull-requests: write`, fără drept de merge),
FALLBACK_USER (implicit dhongu).
"""
from __future__ import annotations

import os
import re
import sys
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import decide  # noqa: E402

MARK = "tb-notify"
CLOSING = re.compile(r"\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?)\s+#(\d+)", re.IGNORECASE)
QUOTED = re.compile(r"^\s*>")
MEMBERS = {"MEMBER", "OWNER", "COLLABORATOR"}
BRANCH = re.compile(r"(?:repro|fix)-(\d+)$")
SETUP = "Set up job"
MINE = "bug-ul e al tău"


def issue_number(body: str | None, branch: str) -> int | None:
    """The bug a PR fixes: the last closing keyword outside quoted lines, else the branch's number."""
    found = [m.group(1) for line in (body or "").splitlines() if not QUOTED.match(line)
             for m in CLOSING.finditer(line)]
    if found:
        return int(found[-1])
    found = BRANCH.search(branch)
    return int(found.group(1)) if found else None


def is_human(user: dict | None) -> bool:
    return bool(user) and user.get("type") == "User" and not user["login"].endswith("[bot]")


def owners(issue: dict | None, fallback: str) -> list[str]:
    """Assignees of the bug, else its author when a person of the organization, else the fallback."""
    if issue:
        assigned = [u["login"] for u in issue.get("assignees") or [] if is_human(u)]
        if assigned:
            return assigned
        if is_human(issue.get("user")) and issue.get("author_association") in MEMBERS:
            return [issue["user"]["login"]]
    return [fallback]


def last_runs(runs: list[dict]) -> list[dict]:
    """The last run of each workflow on the head, without the runs of this job's own workflows."""
    last: dict = {}
    for run in runs:
        if run.get("path", "").endswith(("/automerge.yml", "/notify.yml")):
            continue
        if run["workflow_id"] not in last or run["created_at"] > last[run["workflow_id"]]["created_at"]:
            last[run["workflow_id"]] = run
    return list(last.values())


def ci_state(runs: list[dict]) -> tuple[str, str]:
    """('green' | 'pending' | 'red', what) from the last run of each workflow on the head."""
    last = last_runs(runs)
    for run in last:
        if run["status"] != "completed":
            return "pending", run["name"]
    for run in last:
        if run["conclusion"] not in decide.PASSED:
            return "red", f"{run['name']} ({run['conclusion']})"
    return "green", ""


def runner_failed(job: dict) -> bool:
    """A job that died before any step of the workflow: it has no step, or only `Set up job` failed."""
    if job.get("conclusion") != "failure":
        return False
    steps = job.get("steps") or []
    return not steps or [s["name"] for s in steps if s.get("conclusion") == "failure"] == [SETUP]


def runner_failures(repo: str, runs: list[dict], read: str) -> str:
    """The jobs that died on their runner, when nothing else made the head red; else ''.

    A cancelled job is not a cause (a failed job cancels its siblings). A red run with no failed
    job, or with one that failed in a step of its own, keeps the head red for its owner.
    """
    dead = []
    for run in last_runs(runs):
        if run["conclusion"] in decide.PASSED:
            continue
        try:
            jobs = list(decide.pages(f"/repos/{repo}/actions/runs/{run['id']}/jobs", read, "jobs"))
        except urllib.error.HTTPError:
            return ""
        bad = [job for job in jobs if job.get("conclusion") not in decide.PASSED | {"cancelled"}]
        if not bad or not all(runner_failed(job) for job in bad):
            return ""
        dead += [f"{job['name']} (runner {job.get('runner_name') or 'necunoscut'})" for job in bad]
    return ", ".join(dead)


def reasons(pr: dict, labels: set[str], ci: tuple[str, str]) -> dict[str, str]:
    """Why a person is needed: key -> sentence. Empty when nothing waits on a person."""
    if pr["state"] != "open" or "no-merge" in labels:
        return {}
    out: dict[str, str] = {}
    repro = pr["title"].startswith("[19.0][REPRO]") or "[REPRO]" in pr["title"]
    if "needs-pacioli" in labels:
        out["pacioli"] = "Decizie contabilă: PR-ul are `needs-pacioli`, îl hotărăște omul, nu agenții."
    if ci[0] == "red" and not repro:
        out["ci-red"] = f"Verificările au picat pe ultimul commit: {ci[1]}. Agenții nu-l repară singuri."
    if ci[0] == "infra":
        out["ci-infra"] = (f"Verificările n-au ajuns să ruleze pe ultimul commit: {ci[1]} a picat la "
                           f"pregătirea jobului (`{SETUP}`), înainte de orice pas. Nu ține de codul PR-ului: "
                           "verifică runnerul (disc, rețea), apoi relansează jobul.")
    clean = "argus-ok" in labels and ("mentor-ok" in labels or "mentor-skip" in labels)
    if clean and ci[0] == "green" and not repro and "automerge" not in labels and "needs-pacioli" not in labels:
        notes = []
        if "risk-high" in labels:
            notes.append("risc mare")
        elif "risk-low" in labels:
            notes.append("risc mic, poți pune `automerge`")
        if "wip" in labels:
            notes.append("scoate `wip` înainte de merge")
        if pr.get("draft"):
            notes.append("e încă draft")
        out["ready"] = "Gata de unit: Argus și Mentor curați, verificările trecute. " + (
            "(" + "; ".join(notes) + ") " if notes else "") + "Citește reparația și hotărăște."
    return out


def marker(key: str, sha: str) -> str:
    return f"<!-- {MARK}:{key}:{'-' if key == 'pacioli' else sha[:9]} -->"


def say(repo: str, number: int, pr: dict, who: list[str], found: dict[str, str], token: str, read: str,
        why: str = "", assign: bool = True) -> list[str]:
    """Comment with the mentions; `why` goes in brackets after them. `assign`: also review and assignee."""
    existing = "\n".join(c["body"] for c in decide.pages(f"/repos/{repo}/issues/{number}/comments", read))
    lines, new = [], {k: v for k, v in found.items() if marker(k, pr["head"]["sha"]) not in existing}
    for key in found.keys() - new.keys():
        lines.append(f"- #{number}: `{key}` spus deja.")
    if not new:
        return lines
    mentions = " ".join(f"@{u}" for u in who)
    body = f"{mentions}, e nevoie de tine aici{f' ({why})' if why else ''}:\n\n"
    body += "\n".join(f"- {t}" for t in new.values())
    body += "\n\n" + "\n".join(marker(k, pr["head"]["sha"]) for k in new)
    decide.api("POST", f"/repos/{repo}/issues/{number}/comments", token, {"body": body})
    author = pr["user"]["login"]
    people = [u for u in who if u != author]
    for path, data in (
        (f"/repos/{repo}/pulls/{number}/requested_reviewers", {"reviewers": people}),
        (f"/repos/{repo}/issues/{number}/assignees", {"assignees": who}),
    ) if assign else ():
        try:
            decide.api("POST", path, token, data)
        except urllib.error.HTTPError as err:  # best effort: the comment already notified
            lines.append(f"- #{number}: {path.rsplit('/', 1)[-1]} refuzat ({err.code}).")
    lines.append(f"- #{number}: anunțat {mentions} ({', '.join(new)}).")
    return lines


def main() -> None:
    repo, numbers = sys.argv[1], sys.argv[2:]
    read = os.environ["READ_TOKEN"]
    token = os.environ.get("NOTIFY_TOKEN") or read
    fallback = os.environ.get("FALLBACK_USER") or "dhongu"
    lines = []
    for number in dict.fromkeys(int(n) for n in numbers):
        pr = decide.api("GET", f"/repos/{repo}/pulls/{number}", read)
        labels = {lab["name"].lower() for lab in pr["labels"]}
        runs = list(decide.pages(f"/repos/{repo}/actions/runs?head_sha={pr['head']['sha']}", read, "workflow_runs"))
        ci = ci_state(runs)
        if ci[0] == "red":
            dead = runner_failures(repo, runs, read)
            ci = ("infra", dead) if dead else ci
        found = reasons(pr, labels, ci)
        if not found:
            lines.append(f"- #{number}: nimic pentru om.")
            continue
        broken = {"ci-infra": found.pop("ci-infra")} if "ci-infra" in found else {}
        if broken:  # the runner is not the bug owner's to repair
            lines += say(repo, number, pr, [fallback], broken, token, read, assign=False)
        if not found:
            continue
        issue = None
        n = issue_number(pr.get("body"), pr["head"]["ref"])
        if n:
            try:
                issue = decide.api("GET", f"/repos/{repo}/issues/{n}", read)
            except urllib.error.HTTPError:
                issue = None
        who = owners(issue, "")
        mine = who != [""]
        lines += say(repo, number, pr, who if mine else [fallback], found, token, read, why=MINE if mine else "")
    text = "## Anunț pentru om\n\n" + ("\n".join(lines) or "Niciun PR de verificat.") + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(text)


if __name__ == "__main__":
    main()

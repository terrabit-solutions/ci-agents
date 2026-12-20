#!/usr/bin/env python3
"""Unește un PR al unei suite când e gata: eticheta automerge, Argus și Mentor curați, nimic în lucru.

Rulează după fiecare workflow terminat pe un PR (teste, Argus, Mentor) și când se pune o etichetă.
Fără AI: decide doar din starea PR-ului pe GitHub. PR-ul se unește dacă, pe ultimul commit:

- e deschis, nu e draft, are `automerge` și `argus-ok`, plus `mentor-ok` (în afară de `mentor-skip`);
- n-are `wip`, `needs-pacioli` sau `no-merge`;
- ultimul review Argus e pe ultimul commit care nu e al lui Mentor (un push sărit de Argus nu trece);
- nu mai rulează nimic pe ramura PR-ului, iar toate rulările de pe ultimul commit au trecut;
- GitHub îl dă ca unibil fără conflicte.

Cu AUTO_RISK_LOW=1 (oprit implicit), un `[FIX]` al lui Hefaistos fără eticheta `automerge` se
unește totuși când clasificatorul (risk.py) îl dă `low` pe diff-ul de acum: aceleași condiții,
dar `wip` și draft nu-l mai opresc. Doar un PR cu ținta AUTO_RISK_BASE (implicit `19.0`) intră pe
această cale: un `[FIX]` spre `staging` sau `main` așteaptă eticheta `automerge`. Un PR draft sau cu `wip` e întâi pus Ready și i se scoate
`wip`, chiar dacă n-are încă `mentor-ok` (Mentor nu rulează pe draft: Ready îl pornește pe el, iar
`mentor-ok` îl aduce); se unește la o rulare următoare, când toate condițiile sunt îndeplinite.

Citirile se fac cu GITHUB_TOKEN (READ_TOKEN), merge-ul cu tokenul aplicației Argus (MERGE_TOKEN),
legat de commit-ul verificat, ca un push venit între timp să nu fie unit nevăzut.

Folosire: python3 decide.py <owner/repo> <număr PR> [<număr PR> ...]
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import risk  # noqa: E402

API = "https://api.github.com"
ARGUS = "argus-terrabit[bot]"
MENTOR = "mentor-terrabit[bot]"
HEFAISTOS = "hefaistos-terrabit[bot]"
STOP = {"wip", "needs-pacioli", "no-merge"}
PASSED = {"success", "skipped", "neutral"}


def api(method: str, path: str, token: str, data: dict | None = None):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(data).encode() if data else None)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Authorization", f"Bearer {token}")
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read() or b"null")


def pages(path: str, token: str, key: str | None = None):
    sep = "&" if "?" in path else "?"
    page = 1
    while True:
        batch = api("GET", f"{path}{sep}per_page=100&page={page}", token)
        items = batch[key] if key else batch
        yield from items
        if len(items) < 100:
            return
        page += 1


def is_automerge(run: dict) -> bool:
    return str(run["id"]) == os.environ.get("GITHUB_RUN_ID") or run.get("path", "").endswith("/automerge.yml")


def auto_candidate(pr: dict) -> bool:
    """A repair by Hefaistos that may be merged on its risk alone (never a bare [REPRO])."""
    return pr["user"]["login"] == HEFAISTOS and "[FIX]" in pr["title"]


def why_not(repo: str, number: int, read: str, auto: bool = False) -> tuple[str | None, dict]:
    pr = api("GET", f"/repos/{repo}/pulls/{number}", read)
    labels = {lab["name"].lower() for lab in pr["labels"]}
    pr["_by_risk"] = False
    if pr["state"] != "open":
        return "nu e deschis", pr
    if "automerge" not in labels:
        if not (auto and auto_candidate(pr)):
            return "n-are eticheta automerge", pr
        base = os.environ.get("AUTO_RISK_BASE") or "19.0"
        if pr["base"]["ref"] != base:
            return f"n-are automerge și ținta e `{pr['base']['ref']}`, nu `{base}`", pr
        level, reasons = risk.classify(risk.pr_files(repo, number, read))
        if level != "low":
            return "n-are automerge și riscul nu e mic: " + "; ".join(reasons[:3]), pr
        pr["_by_risk"] = True
    stop = STOP - {"wip"} if pr["_by_risk"] else STOP
    if pr["draft"] and not pr["_by_risk"]:
        return "e draft", pr
    if labels & stop:
        return "are " + ", ".join(sorted(labels & stop)), pr
    if "argus-ok" not in labels:
        return "n-are argus-ok", pr
    pr["_mentor_pending"] = "mentor-ok" not in labels and "mentor-skip" not in labels
    if pr["_mentor_pending"] and not pr["_by_risk"]:
        return "n-are mentor-ok", pr
    head, branch = pr["head"]["sha"], pr["head"]["ref"]

    # Argus must have reviewed the last commit that is not Mentor's own.
    commits = list(pages(f"/repos/{repo}/pulls/{number}/commits", read))
    authored = [c["sha"] for c in commits if (c.get("author") or {}).get("login") != MENTOR]
    reviews = [r for r in pages(f"/repos/{repo}/pulls/{number}/reviews", read) if r["user"]["login"] == ARGUS]
    if not authored or not reviews or reviews[-1]["commit_id"] != authored[-1]:
        return "ultimul commit al autorului n-are review Argus", pr

    # Nothing still running on the PR's branch (the sheet of an earlier head, tests, ...);
    # this workflow's own runs aside.
    branch_q = urllib.parse.quote(branch, safe="")
    for status in ("queued", "in_progress", "waiting", "pending", "requested"):
        for run in pages(f"/repos/{repo}/actions/runs?branch={branch_q}&status={status}", read, "workflow_runs"):
            if not is_automerge(run):
                return f"rulează încă {run['name']} ({run['id']})", pr

    # On the head, the last run of each workflow passed (an earlier one may have been
    # cancelled by a newer run of the same workflow, as at "Ready for review").
    last = {}
    for run in pages(f"/repos/{repo}/actions/runs?head_sha={head}", read, "workflow_runs"):
        if is_automerge(run):
            continue
        if run["workflow_id"] not in last or run["created_at"] > last[run["workflow_id"]]["created_at"]:
            last[run["workflow_id"]] = run
    for run in last.values():
        if run["status"] != "completed":
            return f"rulează încă {run['name']} ({run['id']})", pr
        if run["conclusion"] not in PASSED:
            return f"{run['name']} s-a terminat cu {run['conclusion']} ({run['id']})", pr

    # GitHub computes mergeability lazily: read it again once it is known.
    by_risk, pending = pr["_by_risk"], pr["_mentor_pending"]
    pr = api("GET", f"/repos/{repo}/pulls/{number}", read)
    pr["_by_risk"], pr["_mentor_pending"] = by_risk, pending
    if pr["head"]["sha"] != head:
        return "a apărut un commit nou", pr
    if pr.get("mergeable") is not True:
        return f"GitHub nu-l dă unibil ({pr.get('mergeable_state')})", pr
    # Mentor does not run on a draft: a low-risk repair waits for it as a draft only until it
    # is taken out of draft (main() does that), then Mentor writes the sheet and sets mentor-ok.
    if pr["_mentor_pending"] and not (pr["draft"] or any(lab["name"].lower() == "wip" for lab in pr["labels"])):
        return "n-are mentor-ok", pr
    return None, pr


def ready(repo: str, pr: dict, token: str) -> str:
    """Take a repair judged low-risk out of draft and `wip`; the next run merges it."""
    number = pr["number"]
    try:
        if pr["draft"]:
            answer = api("POST", "/graphql", token, {
                "query": "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
                         "{ clientMutationId } }",
                "variables": {"id": pr["node_id"]}})
            if answer.get("errors"):
                return f"n-am putut să-l pun Ready ({answer['errors'][0].get('message', '?')[:120]})."
        if any(lab["name"].lower() == "wip" for lab in pr["labels"]):
            api("DELETE", f"/repos/{repo}/issues/{number}/labels/wip", token)
        if pr["_mentor_pending"]:
            text = ("Risc mic (`risk.py`), Argus curat, verificările trecute: scot `wip` și îl pun Ready, ca "
                    "să pornească Mentor (fișa și capturile; nu rulează pe draft). Se unește când Mentor e "
                    "curat și verificările de pe Ready au trecut. `no-merge` îl oprește.")
        else:
            text = ("Risc mic (`risk.py`), Argus și Mentor curați, verificările trecute: scot `wip` și îl pun "
                    "Ready. Se unește la rularea următoare, după verificările de pe Ready. `no-merge` îl oprește.")
        api("POST", f"/repos/{repo}/issues/{number}/comments", token, {"body": text})
    except urllib.error.HTTPError as err:
        return f"n-am putut să-l pun Ready ({err.code})."
    return ("risc mic: scos din draft și `wip`, pornește Mentor, se unește după el." if pr["_mentor_pending"]
            else "risc mic: scos din draft și `wip`, se unește la rularea următoare.")


def main() -> None:
    repo, numbers = sys.argv[1], sys.argv[2:]
    read, merge = os.environ["READ_TOKEN"], os.environ["MERGE_TOKEN"]
    method = os.environ.get("MERGE_METHOD", "merge")
    auto = os.environ.get("AUTO_RISK_LOW") == "1"
    lines = []
    for number in dict.fromkeys(int(n) for n in numbers):
        reason, pr = why_not(repo, number, read, auto)
        if reason:
            lines.append(f"- #{number}: nu se unește, {reason}.")
            continue
        head = pr["head"]["sha"]
        if pr["_by_risk"] and (pr["draft"] or any(lab["name"].lower() == "wip" for lab in pr["labels"])):
            lines.append(f"- #{number}: {ready(repo, pr, merge)}")
            continue
        try:
            api("PUT", f"/repos/{repo}/pulls/{number}/merge", merge, {"merge_method": method, "sha": head})
        except urllib.error.HTTPError as err:
            lines.append(f"- #{number}: GitHub a refuzat merge-ul ({err.code}: {err.read().decode()[:200]}).")
            continue
        why = ("riscul diff-ului e mic (`risk.py`), fără eticheta `automerge`" if pr["_by_risk"]
               else "eticheta `automerge`")
        api("POST", f"/repos/{repo}/issues/{number}/comments", merge, {"body": (
            f"Merge automat pe `{head[:9]}`: {why}, review Argus curat, fișa și capturile "
            "Mentor curate, toate verificările trecute. Eticheta `no-merge` îl oprește pe un PR viitor.")})
        lines.append(f"- #{number}: unit pe {head[:9]}.")
    text = "## Merge automat\n\n" + ("\n".join(lines) or "Niciun PR de verificat.") + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(text)


if __name__ == "__main__":
    main()

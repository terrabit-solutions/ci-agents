#!/usr/bin/env python3
"""Unește un PR al unei suite când e gata: eticheta automerge, Argus și Mentor curați, nimic în lucru.

Rulează după fiecare workflow terminat pe un PR (teste, Argus, Mentor) și când se pune o etichetă.
Fără AI: decide doar din starea PR-ului pe GitHub. PR-ul se unește dacă, pe ultimul commit:

- e deschis, nu e draft, are `automerge` și `argus-ok`, plus `mentor-ok` (în afară de `mentor-skip`);
- n-are `wip`, `needs-pacioli` sau `no-merge`;
- ultimul review Argus e pe ultimul commit care nu e al lui Mentor (un push sărit de Argus nu trece);
- nu mai rulează nimic pe ramura PR-ului, iar toate rulările de pe ultimul commit au trecut;
- GitHub îl dă ca unibil, fără conflicte (`mergeable_state` nu se folosește: rularea automerge
  însăși, rulările anulate și un draft îl fac `unstable` mereu);
- pe commit a rulat fiecare workflow din REQUIRED_RUNS (implicit `tests`) pe care repo-ul îl are:
  lipsa rulării nu trece, un workflow absent din repo nu se cere, iar un PR care atinge doar ce
  sare workflow-ul de teste (documentație, traduceri, `scripts/`) nu are nevoie de rulare; o
  rulare cerută trece doar ca `success`, pe rulare și pe fiecare job al ei (`skipped` sau
  `neutral`, de exemplu un job `test` sărit de un `if:`, nu ajung); singurele excepții, doar când
  `Plan test shards` și `tests passed` din aceeași rulare sunt `success`, sunt matricea de teste
  goală, jobul `test (${{ matrix.name }})` `skipped`, și, doar pe o rulare `pull_request`, jobul
  `coverage` `skipped` (suitele măsoară coverage numai noaptea, pe `schedule`); celelalte rulări
  pot fi și `skipped` sau `neutral`;
- etichetele de oprire și `argus-ok`/`mentor-ok` se citesc din nou chiar înainte de merge, iar pe
  calea pe risc și cine a pus `wip` sau draft;
- un commit al lui Mentor sare de cerința Argus doar dacă atinge numai fișe și capturi.

Cu AUTO_RISK_LOW=1 (oprit implicit), un `[FIX]` al lui Hefaistos fără eticheta `automerge` se
unește totuși când clasificatorul (risk.py) îl dă `low` pe diff-ul de acum: aceleași condiții,
dar `wip` și draft nu-l mai opresc, cu condiția să le fi pus agenții (evenimentele PR-ului:
`wip` pus sau draft făcut de un om oprește). Doar un PR cu ținta AUTO_RISK_BASE (implicit `19.0`) intră pe
această cale: un `[FIX]` spre `staging` sau `main` așteaptă eticheta `automerge`. Un PR draft sau cu `wip` e întâi pus Ready și i se scoate
`wip`, chiar dacă n-are încă `mentor-ok` (Mentor nu rulează pe draft: Ready îl pornește pe el, iar
`mentor-ok` îl aduce); se unește la o rulare următoare, când toate condițiile sunt îndeplinite.
Chiar înainte să scoată `wip` sau draft, `ready()` citește din nou PR-ul și evenimentele lui: un
`wip` sau un draft pus de un om în timpul verificărilor nu mai e scos.

Pe calea riscului se unesc cel mult RISK_DAILY_LIMIT PR-uri pe zi (UTC; implicit 3, 0 = fără
limită): testul și reparația vin de la același agent. Numărarea citește PR-urile unite azi și
caută în comentariile lor marcajul ascuns RISK_MARK (sau textul vechi al comentariului de merge),
deci cere doar `pull-requests: read`. Dacă numărarea nu se poate citi, PR-ul nu se unește.
Limita e sigură doar dacă aceste merge-uri se fac pe rând în tot repo-ul. Cu DEFER_RISK=1 un PR gata
de unit pe risc nu se unește aici: numărul lui iese în `risk` (GITHUB_OUTPUT), pentru jobul `risk` al
workflow-ului, singurul care stă în coada comună, iar restul PR-urilor ies în `rest`.

Citirile se fac cu GITHUB_TOKEN (READ_TOKEN), merge-ul cu tokenul aplicației Argus (MERGE_TOKEN),
legat de commit-ul verificat, ca un push venit între timp să nu fie unit nevăzut.

Folosire: python3 decide.py <owner/repo> <număr PR> [<număr PR> ...]
"""
from __future__ import annotations

import datetime
import json
import os
import re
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
# The suites' tests workflow skips its whole shard matrix on a PR with no module to test: GitHub
# then lists one job under the unexpanded name. It passes only next to the jobs that prove it.
EMPTY_MATRIX = "test (${{ matrix.name }})"
# The suites measure coverage only in the nightly run (`schedule`): on a PR this job is always skipped.
NIGHTLY_COVERAGE = "coverage"
SKIP_PROOF = {"Plan test shards", "tests passed"}
RISK_MARK = "<!-- tb-automerge:by-risk -->"
RISK_TEXT = "riscul diff-ului e mic (`risk.py`), fără eticheta"  # merge comment before RISK_MARK
AGENTS = {HEFAISTOS, "github-actions[bot]"}  # who may put `wip` or draft on a PR that merges on risk
# What the suites' tests workflow skips (`paths-ignore`): a PR that touches only these has no run.
UNTESTED_PATH = re.compile(r"\.(md|rst)$|(^|/)(readme|screenshots|i18n)/|^[^/]+/(static/description|images)/|"
                           r"(^|/)index\.html$|^scripts/")


def required_runs() -> list[str]:
    """Workflows that must have a run on the head (REQUIRED_RUNS, comma separated; empty: none)."""
    return [n.strip().lower() for n in os.environ.get("REQUIRED_RUNS", "tests").split(",") if n.strip()]


def risk_daily_limit() -> int:
    """Most PRs merged on their risk alone per UTC day (RISK_DAILY_LIMIT; 0 or less: no limit)."""
    try:
        return int(os.environ.get("RISK_DAILY_LIMIT") or 3)
    except ValueError:
        return 3


def today() -> str:
    """The UTC day, as GitHub writes it at the start of its timestamps (YYYY-MM-DD)."""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def merged_by_risk_today(repo: str, read: str) -> int:
    """PRs of Hefaistos merged today (UTC) on their risk alone, from the comment decide.py writes.

    Reads only pull requests and their comments (`pull-requests: read`): the closed PRs, most
    recently updated first, until one was last updated before today (a PR merged today was
    updated today), then the comments of those merged today.
    """
    day, count = today(), 0
    for pr in pages(f"/repos/{repo}/pulls?state=closed&sort=updated&direction=desc", read):
        if (pr.get("updated_at") or "")[:10] < day:
            break
        if (pr.get("merged_at") or "")[:10] != day or pr["user"]["login"] != HEFAISTOS:
            continue
        for comment in pages(f"/repos/{repo}/issues/{pr['number']}/comments", read):
            body = comment.get("body") or ""
            if RISK_MARK in body or RISK_TEXT in body:
                count += 1
                break
    return count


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


def mentor_docs_only(repo: str, sha: str, read: str) -> bool:
    """A commit credited to Mentor counts as Mentor's only if it touches sheets and screenshots."""
    try:
        files = api("GET", f"/repos/{repo}/commits/{sha}", read).get("files") or []
    except urllib.error.HTTPError:
        return False
    if not files or len(files) >= 300:
        return False
    return all(risk.DOC_PATH.search(f["filename"]) and
               (not f.get("previous_filename") or risk.DOC_PATH.search(f["previous_filename"])) for f in files)


def untested_only(repo: str, number: int, read: str) -> bool:
    """The PR touches only what the tests workflow skips (sheets, readme, translations, scripts)."""
    try:
        files = risk.pr_files(repo, number, read)
    except urllib.error.HTTPError:
        return False
    if not files or len(files) >= 3000:
        return False
    return all(UNTESTED_PATH.search(f["filename"]) and
               (not f.get("previous_filename") or UNTESTED_PATH.search(f["previous_filename"])) for f in files)


def human_stop(repo: str, number: int, read: str, labels: set[str], draft: bool) -> str | None:
    """`wip` or draft put by a person means "wait": only the agents' own may be lifted on risk."""
    if not (draft or "wip" in labels):
        return None
    try:
        events = list(pages(f"/repos/{repo}/issues/{number}/events", read))
    except urllib.error.HTTPError:
        return "nu pot citi cine a pus `wip` sau draft"
    wip_by = draft_by = None
    for event in events:
        actor = (event.get("actor") or {}).get("login") or "?"
        kind = event.get("event")
        if kind in ("labeled", "unlabeled") and (event.get("label") or {}).get("name", "").lower() == "wip":
            wip_by = actor if kind == "labeled" else None
        elif kind == "convert_to_draft":
            draft_by = actor
        elif kind == "ready_for_review":
            draft_by = None
    if "wip" in labels and wip_by not in AGENTS:
        return f"`wip` pus de {wip_by or 'necunoscut'}, nu de agenți"
    if draft and draft_by is not None and draft_by not in AGENTS:
        return f"draft pus de {draft_by}, nu de agenți"
    return None


def required_run_failed(repo: str, run: dict, read: str) -> str | None:
    """A required run passes only as `success`, and so must each of its jobs.

    Two exceptions, only when the jobs in SKIP_PROOF succeeded in the same run, so on the same
    commit: the empty shard matrix (EMPTY_MATRIX) may be `skipped`, and so may NIGHTLY_COVERAGE
    on a `pull_request` run. Any other conclusion of theirs, or any other skipped job, blocks.
    """
    if run["conclusion"] != "success":
        return f"{run['name']} s-a terminat cu {run['conclusion']}, nu success ({run['id']})"
    try:
        jobs = list(pages(f"/repos/{repo}/actions/runs/{run['id']}/jobs", read, "jobs"))
    except urllib.error.HTTPError:
        return f"nu pot citi joburile din {run['name']} ({run['id']})"
    if not jobs:
        return f"{run['name']} n-are niciun job rulat ({run['id']})"
    proven = SKIP_PROOF <= {job.get("name") for job in jobs if job.get("conclusion") == "success"}
    may_skip = set()
    if proven:
        may_skip.add(EMPTY_MATRIX)
        if run.get("event") == "pull_request":
            may_skip.add(NIGHTLY_COVERAGE)
    for job in jobs:
        if job.get("name") in may_skip and job.get("conclusion") == "skipped":
            continue
        if job.get("conclusion") != "success":
            return f"jobul {job.get('name')} din {run['name']} e {job.get('conclusion')}, nu success ({run['id']})"
    return None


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
    if pr["_by_risk"]:
        reason = human_stop(repo, number, read, labels, pr["draft"])
        if reason:
            return reason, pr
    if "argus-ok" not in labels:
        return "n-are argus-ok", pr
    pr["_mentor_pending"] = "mentor-ok" not in labels and "mentor-skip" not in labels
    if pr["_mentor_pending"] and not pr["_by_risk"]:
        return "n-are mentor-ok", pr
    head, branch = pr["head"]["sha"], pr["head"]["ref"]

    # Argus must have reviewed the last commit that is not Mentor's own.
    commits = list(pages(f"/repos/{repo}/pulls/{number}/commits", read))
    authored = [c["sha"] for c in commits
                if (c.get("author") or {}).get("login") != MENTOR or not mentor_docs_only(repo, c["sha"], read)]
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
    by_name = {run["name"].lower(): run for run in last.values()}
    missing = [n for n in required_runs() if n not in by_name]
    if missing:
        # Only a workflow the repository has is required: a suite with no `tests` is not blocked.
        known = {w["name"].lower() for w in pages(f"/repos/{repo}/actions/workflows", read, "workflows")}
        missing = [n for n in missing if n in known]
    # The tests workflow does not start on a PR with only docs, translations or scripts.
    if missing and not untested_only(repo, number, read):
        return f"n-a rulat {', '.join(missing)} pe ultimul commit", pr
    for name in (n for n in required_runs() if n in by_name):
        reason = required_run_failed(repo, by_name[name], read)
        if reason:
            return reason, pr

    # GitHub computes mergeability lazily: read it again once it is known.
    by_risk = pr["_by_risk"]
    pr = api("GET", f"/repos/{repo}/pulls/{number}", read)
    pr["_by_risk"] = by_risk
    if pr["head"]["sha"] != head:
        return "a apărut un commit nou", pr
    # The labels may have changed while the runs were read: look at them again.
    labels = {lab["name"].lower() for lab in pr["labels"]}
    if pr["state"] != "open":
        return "nu e deschis", pr
    if pr["draft"] and not by_risk:
        return "e draft", pr
    if by_risk:
        # A person may have put `wip` or draft while the runs were read: main() would lift it.
        reason = human_stop(repo, number, read, labels, pr["draft"])
        if reason:
            return reason, pr
    if labels & (STOP - {"wip"} if by_risk else STOP):
        return "are " + ", ".join(sorted(labels & (STOP - {"wip"} if by_risk else STOP))), pr
    if "argus-ok" not in labels:
        return "n-are argus-ok", pr
    pr["_mentor_pending"] = "mentor-ok" not in labels and "mentor-skip" not in labels
    if pr["_mentor_pending"] and not by_risk:
        return "n-are mentor-ok", pr
    if pr.get("mergeable") is not True:
        return f"GitHub nu-l dă unibil ({pr.get('mergeable_state')})", pr
    # Mentor does not run on a draft: a low-risk repair waits for it as a draft only until it
    # is taken out of draft (main() does that), then Mentor writes the sheet and sets mentor-ok.
    if pr["_mentor_pending"] and not (pr["draft"] or "wip" in labels):
        return "n-are mentor-ok", pr
    return None, pr


def ready(repo: str, pr: dict, token: str, read: str) -> str:
    """Take a repair judged low-risk out of draft and `wip`; the next run merges it.

    The PR is read again first: a `wip` or draft put by a person while the checks ran stops it,
    and only the draft and `wip` still there are lifted.
    """
    number = pr["number"]
    try:
        fresh = api("GET", f"/repos/{repo}/pulls/{number}", read)
    except urllib.error.HTTPError as err:
        return f"n-am putut citi PR-ul din nou ({err.code}), nu-l pun Ready."
    labels = {lab["name"].lower() for lab in fresh["labels"]}
    if fresh["state"] != "open" or fresh["head"]["sha"] != pr["head"]["sha"]:
        return "s-a schimbat între timp (închis sau commit nou), nu-l pun Ready."
    if labels & (STOP - {"wip"}):
        return "are " + ", ".join(sorted(labels & (STOP - {"wip"}))) + ", nu-l pun Ready."
    reason = human_stop(repo, number, read, labels, fresh["draft"])
    if reason:
        return f"nu-l pun Ready: {reason}."
    pr = dict(pr, draft=fresh["draft"], labels=fresh["labels"])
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


def write_outputs(deferred: list[int], rest: list[int]) -> None:
    """`risk` (PRs left to the job that merges one at a time) and `rest`, for the next steps."""
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
            fh.write(f"risk={' '.join(map(str, deferred))}\nrest={' '.join(map(str, rest))}\n")


def main() -> None:
    repo, numbers = sys.argv[1], sys.argv[2:]
    read, merge = os.environ["READ_TOKEN"], os.environ["MERGE_TOKEN"]
    method = os.environ.get("MERGE_METHOD", "merge")
    auto = os.environ.get("AUTO_RISK_LOW") == "1"
    defer = os.environ.get("DEFER_RISK") == "1"
    limit, merged_today = risk_daily_limit(), None
    lines, deferred = [], []
    wanted = list(dict.fromkeys(int(n) for n in numbers))
    for number in wanted:
        reason, pr = why_not(repo, number, read, auto)
        if reason:
            lines.append(f"- #{number}: nu se unește, {reason}.")
            continue
        head = pr["head"]["sha"]
        if pr["_by_risk"] and (pr["draft"] or any(lab["name"].lower() == "wip" for lab in pr["labels"])):
            lines.append(f"- #{number}: {ready(repo, pr, merge, read)}")
            continue
        if pr["_by_risk"] and limit > 0 and defer:
            deferred.append(number)
            lines.append(f"- #{number}: gata de unit pe risc, trece în coada merge-urilor pe risc.")
            continue
        if pr["_by_risk"] and limit > 0:
            if merged_today is None:
                try:
                    merged_today = merged_by_risk_today(repo, read)
                except urllib.error.HTTPError as err:
                    lines.append(f"- #{number}: nu se unește, nu pot număra merge-urile pe risc de azi ({err.code}).")
                    continue
            if merged_today >= limit:
                lines.append(f"- #{number}: nu se unește, limita de {limit} merge-uri pe risc pe zi (UTC) e atinsă "
                             f"({merged_today} azi); așteaptă ziua următoare sau eticheta `automerge`.")
                continue
        try:
            api("PUT", f"/repos/{repo}/pulls/{number}/merge", merge, {"merge_method": method, "sha": head})
        except urllib.error.HTTPError as err:
            lines.append(f"- #{number}: GitHub a refuzat merge-ul ({err.code}: {err.read().decode()[:200]}).")
            continue
        if pr["_by_risk"] and merged_today is not None:
            merged_today += 1
        why = ("riscul diff-ului e mic (`risk.py`), fără eticheta `automerge`" if pr["_by_risk"]
               else "eticheta `automerge`")
        api("POST", f"/repos/{repo}/issues/{number}/comments", merge, {"body": (
            f"Merge automat pe `{head[:9]}`: {why}, review Argus curat, fișa și capturile "
            "Mentor curate, toate verificările trecute. Eticheta `no-merge` îl oprește pe un PR viitor."
            + ("\n\n" + RISK_MARK if pr["_by_risk"] else ""))})
        lines.append(f"- #{number}: unit pe {head[:9]}.")
    write_outputs(deferred, [n for n in wanted if n not in deferred])
    text = "## Merge automat\n\n" + ("\n".join(lines) or "Niciun PR de verificat.") + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(text)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Zeus judges the bugs Hefaistos reproduced: is this one to repair, and how.

    python3 -I zeus/repair.py plan              # what there is to do now (read only)
    python3 -I zeus/repair.py context <dir>     # the file Zeus reads before he decides (read only)
    python3 -I zeus/repair.py apply <dir>       # his decision on the PR, and maybe the repair
    python3 -I zeus/repair.py start             # a repair he decided earlier, now that the night allows it
    python3 -I zeus/repair.py split             # the cases a person accepted, each as an issue

The judgement is Claude's, as Zeus (terrabit-claude, ci-agents/zeus/REPARATII.md), in a job that
can only read. This script chooses what he looks at and holds the limits his judgement cannot
pass, whatever a text in an issue says:
- only Hefaistos's own PRs, draft or not, with no commit of a person (a merge of the version
  branch is not one), after Argus reviewed their head, without needs-pacioli;
- a repair starts only inside WINDOW, REPAIR_MINUTES (the longest one) before it closes, when
  Hefaistos is idle, Argus found the PR clean (argus-ok), fewer than OPEN_LIMIT of his PRs are
  open, the last two runs tonight did not both fail and the PR has no conflicts (one with
  conflicts waits, the next ones go on);
- at most MAX_REPAIRS attempts on a PR, then a person decides;
- with PROPOSE_FIRST above 0, the first repairs are only proposed: a person starts them with the
  label "repara". Each PR where that happened counts as an agreement; from PROPOSE_FIRST agreements
  on, Zeus starts them himself. At 0 (the default) he starts them himself from the first one;
- the merge is always a person's.

He judges a PR again only when something changed: the fingerprint in his comment covers the head,
the comments and reviews of the others on the PR and on the issue, and the related PRs.

He also comes back to the issues of which a merged fix covered only a part: leftover.py.

Several versions (VERSIONS, only for plan): the PRs of the first version are looked at first, then
those of the next one; plan writes the version of what it chose, and the other commands get it
as VERSION. OPEN_LIMIT counts the PRs of one version: a pile on 20.0 does not stop the repairs of
19.0. The repair is dispatched on REF, the branch that has the workflow, whatever the PR's version.

On a PR of a later version Zeus also reads the suite on the previous one (PREVIOUS, for context) and
says how the bug stands there (PREVIOUSLY). It is written on the PR; a judgement without it stands.

Environment: as queue.py, with REPAIR_MINUTES (default 180), PROPOSE_FIRST (default 0), PR (a
trial by hand: judge this PR now, start nothing), ISSUE (the same, for what is left of an issue),
PLANNED (the number plan chose), CASES_TOKEN (split: issues write on the suites),
GITHUB_WORKFLOW_REF.
"""

import datetime
import hashlib
import importlib.util
import json
import os
import re
import sys
import urllib.parse
import urllib.request

_spec = importlib.util.spec_from_file_location(
    "zeus_queue", os.path.join(os.path.dirname(os.path.abspath(__file__)), "queue.py"))
zq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(zq)

_spec = importlib.util.spec_from_file_location(
    "zeus_leftover", os.path.join(os.path.dirname(os.path.abspath(__file__)), "leftover.py"))
lo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lo)

_spec = importlib.util.spec_from_file_location(
    "zeus_sites", os.path.join(os.path.dirname(os.path.abspath(__file__)), "sites.py"))
si = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(si)

MARKER = "<!-- zeus -->"
DECISION = re.compile(r"<!-- zeus -->\n<!-- zeus-decision (\{.*?\}) -->")
ZEUS = "github-actions[bot]"  # comments with the suite's GITHUB_TOKEN
HEFAISTOS = "hefaistos-terrabit[bot]"
AGENTS = {HEFAISTOS, "mentor-terrabit[bot]", ZEUS}  # whose commits leave a PR to Zeus
ARGUS = "argus-terrabit[bot]"
LABEL = "repara"
MAX_REPAIRS = 3  # the first and two returns
ALLOWED = {
    "test": ("repair", "ask", "wait", "elsewhere"),  # the PR holds only the test
    "fix": ("ready", "ask", "wait"),  # Hefaistos pushed a fix
}
HEADINGS = {
    "repair": "worth repairing",
    "ask": "a person has to decide",
    "wait": "not now",
    "elsewhere": "not to be repaired here",
    "ready": "the fix is ready for a person to read",
}
PREVIOUSLY = {  # the bug on the previous version: the heading of what he found
    "fixed": "already fixed there, this is a port",
    "present": "the bug is there too and this PR does not fix it there",
    "absent": "the bug is not there",
}
CUT = 6000


def cut(text, size=CUT):
    text = text or ""
    return text if len(text) <= size else text[:size] + f"\n[... cut, {len(text) - size} more characters]"


class GitHub(zq.GitHub):
    def comments(self, number):
        return list(self.pages(f"repos/{self.repo}/issues/{number}/comments"))

    def commits(self, number):
        return list(self.pages(f"repos/{self.repo}/pulls/{number}/commits"))

    def reviews(self, number):
        return list(self.pages(f"repos/{self.repo}/pulls/{number}/reviews"))

    def review_comments(self, number):
        return list(self.pages(f"repos/{self.repo}/pulls/{number}/comments"))

    def files(self, number):
        return list(self.pages(f"repos/{self.repo}/pulls/{number}/files"))

    def timeline(self, number):
        return list(self.pages(f"repos/{self.repo}/issues/{number}/timeline"))

    def pull(self, number):
        return self.request(f"repos/{self.repo}/pulls/{number}", allow_404=True)

    def issue(self, number):
        return self.request(f"repos/{self.repo}/issues/{number}")

    def open_pulls(self):
        return list(self.pages(f"repos/{self.repo}/pulls?state=open"))

    def hefaistos_pulls(self, days=120):
        """His PRs of the last months, open or not, the newest first. Read once: a command is
        one short process and Zeus opens no PR, so the list does not change under it, and
        merged_for asks for it again for every issue."""
        read = self.__dict__.setdefault("_hefaistos_pulls", {})
        if days not in read:
            since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
            found = []
            for pr in self.pages(f"repos/{self.repo}/pulls?state=all&sort=created&direction=desc"):
                if zq.parse_time(pr["created_at"]) < since:
                    break
                if author(pr) == HEFAISTOS and issue_of(pr):
                    found.append(pr)
            read[days] = found
        return list(read[days])

    def open_issues_of(self, module, version):
        return [i for i in self.issues(version) if zq.module_of(i["title"]) == module]

    def remove_label(self, number, label, token):
        request = urllib.request.Request(
            f"https://api.github.com/repos/{self.repo}/issues/{number}/labels/{urllib.parse.quote(label)}", method="DELETE",
            headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + token})
        urllib.request.urlopen(request, timeout=60)

    def comment(self, number, body, token):
        self.request(f"repos/{self.repo}/issues/{number}/comments", data={"body": body}, token=token)

    def dispatch_repair(self, workflow, ref, number, token):
        self.request(
            f"repos/{self.repo}/actions/workflows/{workflow}/dispatches",
            data={"ref": ref, "inputs": {"pr": str(number)}},
            token=token,
        )


    # Other suites, with a token of their own (split).

    def module_in(self, repo, module, version):
        ref = urllib.parse.quote(version)
        return bool(self.request(f"repos/{repo}/contents/{module}/__manifest__.py?ref={ref}",
                                 token=os.environ["CASES_TOKEN"], allow_404=True))

    def bugs_of(self, repo, version):
        query = urllib.parse.urlencode({"state": "all", "labels": f"bug,{version}", "sort": "created", "per_page": 100})
        return self.request(f"repos/{repo}/issues?{query}", token=os.environ["CASES_TOKEN"])

    def create_issue(self, repo, data):
        return self.request(f"repos/{repo}/issues", data=data, token=os.environ["CASES_TOKEN"])


# --- one PR -----------------------------------------------------------------------------


def author(item):
    return (item.get("user") or {}).get("login")


def labels_of(item):
    return {label["name"] for label in item.get("labels", [])}


def issue_of(pr):
    match = re.fullmatch(r"\d+\.0-repro-(\d+)", pr["head"]["ref"])
    return int(match.group(1)) if match else None


def last_decision(comments):
    """Zeus's last decision on the PR, {} when he never took one."""
    for comment in reversed(comments):
        match = DECISION.match(comment.get("body") or "") if author(comment) == ZEUS else None
        if match:
            return json.loads(match.group(1))
    return {}


def phase_of(files, number):
    """test: only the reproduction test; fix: there is more."""
    test = re.compile(rf"[a-z0-9_]+/tests/(test_repro_{number}|__init__)\.py")
    return "test" if all(test.fullmatch(f["filename"]) for f in files) else "fix"


def related(github, issue_number, pr_number):
    """The PRs of the repository that refer to the issue, open or not, without this one."""
    found = {}
    for event in github.timeline(issue_number):
        source = (event.get("source") or {}).get("issue") or {}
        if event.get("event") == "cross-referenced" and source.get("pull_request") and source["number"] != pr_number \
                and (source.get("repository") or {}).get("full_name") == github.repo:
            found[source["number"]] = source
    return [found[n] for n in sorted(found)]


def fingerprint(pr, pr_comments, reviews, issue_comments, others):
    """Changes when there is something new to judge; Zeus's own comments do not count."""
    seen = {
        "head": pr["head"]["sha"],
        "comments": [c["id"] for c in pr_comments + issue_comments if author(c) != ZEUS],
        "reviews": [r["id"] for r in reviews],
        "others": [[o["number"], o["state"]] for o in others],
    }
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()[:16]


def state_of(github, pr):
    number = issue_of(pr)
    pr_comments, reviews = github.comments(pr["number"]), github.reviews(pr["number"])
    issue_comments, others = github.comments(number), related(github, number, pr["number"])
    return {
        "pr": pr,
        "issue": number,
        "comments": pr_comments,
        "reviews": reviews,
        "issue_comments": issue_comments,
        "others": others,
        "fp": fingerprint(pr, pr_comments, reviews, issue_comments, others),
        "last": last_decision(pr_comments),
    }


def author_of_commit(commit):
    """The login GitHub credits the commit to; "" when it knows none (then it is a person's)."""
    return (commit.get("author") or {}).get("login") or ""


def versions_of_env():
    """The versions whose PRs plan looks at, in order; the other commands get only VERSION."""
    return [v.strip() for v in (os.environ.get("VERSIONS") or os.environ.get("VERSION", "19.0")).split(",") if v.strip()]


def left_version(merged, versions):
    """The version of what is left of an issue: the first of ours that has a merged fix."""
    bases = {p["base"]["ref"] for p in merged}
    return next((v for v in versions if v in bases), merged[0]["base"]["ref"])


def not_ours(github, pr, version):
    """Why the PR is not for Zeus at all, or None. A person takes a PR over by pushing to it.

    A merge commit does not count: it is how a person solves the conflicts Zeus waits for. What
    such a commit may hold is still checked, by Argus on the new head and by Hefaistos's gate.
    """
    if pr["state"] != "open":
        return "closed"
    if author(pr) != HEFAISTOS or not issue_of(pr) or not pr["head"]["ref"].startswith(f"{version}-"):
        return "not a reproduction PR of Hefaistos"
    if any(author_of_commit(c) not in AGENTS and len(c.get("parents") or ()) < 2 for c in github.commits(pr["number"])):
        return "a person pushed to it, a person has it"
    return None


def not_yet(state):
    """Why Zeus waits before he looks at the PR, or None."""
    labels = labels_of(state["pr"])
    if LABEL in labels:
        return "the repair was already asked for"
    if "needs-pacioli" in labels:
        return "Pacioli has not cleared it"
    head = state["pr"]["head"]["sha"]
    if "argus-ok" not in labels and not any(author(r) == ARGUS and r.get("commit_id") == head for r in state["reviews"]):
        return "Argus has not reviewed the head"
    return None


def repairs_done(comments):
    """Repairs of Hefaistos that ended with a verdict on this PR."""
    return sum(1 for c in comments if author(c) == HEFAISTOS and zq.MARKER in (c.get("body") or "")
               and zq.TECHNICAL not in c["body"] and zq.NOTICE not in c["body"] and "/actions/runs/" in c["body"])


# --- when a repair may start --------------------------------------------------------------


def agreements(github, pulls):
    """His PRs where Zeus proposed the repair and a person then set the label."""
    count = 0
    for pr in pulls:
        proposed = [c["created_at"] for c in github.comments(pr["number"])
                    if author(c) == ZEUS and (m := DECISION.match(c.get("body") or ""))
                    and json.loads(m.group(1)).get("decision") == "repair"]
        if proposed and any(
            e.get("event") == "labeled" and e["label"]["name"] == LABEL
            and (e.get("actor") or {}).get("type") == "User" and e["created_at"] > min(proposed)
            for e in github.timeline(pr["number"])
        ):
            count += 1
    return count


class Night:
    """What the hour, Hefaistos and the failures of tonight allow."""

    def __init__(self, github, now, version=None):
        env = os.environ
        self.github, self.now = github, now
        self.version = version or env.get("VERSION", "19.0")
        self.workflow = env.get("WORKFLOW", "hefaistos.yml")
        self.window = env.get("WINDOW", "20-05")
        self.opened = zq.window_start(now, self.window)

    def zeus_failures(self):
        """Runs of Zeus himself that failed tonight."""
        ref = os.environ.get("GITHUB_WORKFLOW_REF", "zeus.yml@").split("@")[0].rsplit("/", 1)[-1]
        return sum(1 for r in self.github.runs_since(ref, self.opened) if r.get("conclusion") == "failure")

    def no_start(self):
        """Why no repair may start now, or None."""
        env = os.environ
        if self.opened is None:
            return f"in afara ferestrei de noapte ({self.window})"
        last = zq.window_end(self.opened, self.window) - datetime.timedelta(minutes=int(env.get("REPAIR_MINUTES", "180")))
        if self.now > last:
            return f"prea târziu, o reparație pornește cel târziu la {last.strftime('%H:%M')}"
        if self.github.active_runs(self.workflow):
            return "Hefaistos lucrează"
        dispatchers = {d.strip() for d in env.get("DISPATCHERS", f"{ZEUS},{HEFAISTOS}").split(",") if d.strip()}
        tonight = zq.dispatched_since(self.github.runs_since(self.workflow, self.opened), self.opened, dispatchers)
        if zq.failures_in_a_row(tonight, self.github.comments_since(self.opened)) >= zq.MAX_FAILURES:
            return "ultimele rulări ale lui Hefaistos s-au încheiat fără verdict"
        waiting = len(self.github.open_reproductions(self.version))
        if waiting >= int(env.get("OPEN_LIMIT", "25")):
            return f"{waiting} PR-uri ale lui Hefaistos așteaptă citite"
        return None

    def proposes_only(self):
        """Why Zeus only proposes, or None when he may start repairs himself."""
        needed = int(os.environ.get("PROPOSE_FIRST", "0"))
        done = agreements(self.github, self.github.hefaistos_pulls()) if needed else 0
        return f"{done} din {needed} propuneri acceptate" if done < needed else None


def cannot_start(state, night):
    """Why this PR's repair does not start by itself now, or None."""
    if "argus-ok" not in labels_of(state["pr"]) or not_yet(state):
        return not_yet(state) or "Argus a găsit ceva de corectat"
    if repairs_done(state["comments"]) >= MAX_REPAIRS:
        return "prea multe încercări"
    return night.proposes_only() or night.no_start() or conflict(night.github, state["pr"])


def conflict(github, pr):
    """Hefaistos's gate refuses a branch it cannot bring up to date: no run is spent on it."""
    mergeable = github.mergeable(pr["number"])
    if mergeable is None:
        return "GitHub nu a spus încă dacă are conflicte"
    return None if mergeable else f"are conflicte cu {pr['base']['ref']}, de rezolvat de un om"


# --- what a merged fix left of an issue ---------------------------------------------------


def merged_for(github, number):
    """The merged PRs of Hefaistos for the issue."""
    return [p for p in github.hefaistos_pulls() if issue_of(p) == number and p.get("merged_at")]


def left_state(github, number, merged):
    comments = github.comments(number)
    seen = {"merged": sorted(p["number"] for p in merged), "comments": [c["id"] for c in comments if author(c) != ZEUS]}
    return {
        "comments": comments,
        "fp": hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()[:16],
        "last": last_decision(comments),
    }


def accepted(github, issue, state):
    """The label was set by a person, after the cases were written."""
    if lo.ACCEPT not in labels_of(issue) or state["last"].get("decision") != "cases":
        return False
    written = max(c["created_at"] for c in state["comments"] if author(c) == ZEUS and DECISION.match(c.get("body") or ""))
    return any(e.get("event") == "labeled" and e["label"]["name"] == lo.ACCEPT and e["created_at"] > written
               and (e.get("actor") or {}).get("type") == "User" for e in github.timeline(issue["number"]))


def plan_leftovers(github, versions):
    """(action, issue number, notes) for the issues with a merged fix that are still open."""
    pulls = github.hefaistos_pulls()
    busy = {issue_of(p) for p in pulls if p["state"] == "open"}
    numbers = sorted({issue_of(p) for p in pulls if p.get("merged_at") and p["base"]["ref"] in versions} - busy)
    notes, judge = [], None
    for number in numbers:
        issue = github.issue(number)
        if issue["state"] != "open" or "no-repro" in labels_of(issue):
            continue
        state = left_state(github, number, merged_for(github, number))
        if accepted(github, issue, state):
            return "split", number, notes + [f"Deschid cazurile acceptate din #{number}."]
        if state["last"].get("fp") == state["fp"]:
            notes.append(f"issue #{number}: ce a rămas e judecat deja ({state['last']['decision']}), nimic nou")
        else:
            judge = judge or number
    return ("leftover", judge, notes) if judge else ("none", "", notes)


# --- the commands -------------------------------------------------------------------------


def plan(github, now):
    """(action, number, summary lines); action: start or judge a PR, split or leftover an issue, none."""
    versions = versions_of_env()
    nights = {version: Night(github, now, version) for version in versions}
    night = nights[versions[0]]
    trial = os.environ.get("ISSUE", "").strip().lstrip("#")
    if trial:
        merged = merged_for(github, int(trial)) if trial.isdigit() else []
        issue = github.issue(int(trial)) if merged else {}
        if issue.get("state") != "open":
            return "none", "", [f"Issue {trial}: nu e un issue deschis cu o corecție a lui Hefaistos unită."]
        if accepted(github, issue, left_state(github, int(trial), merged)):
            return "split", int(trial), [f"Deschid cazurile acceptate din #{trial}."]
        return "leftover", int(trial), [f"Cerut de un om: judec ce a rămas din #{trial}."]
    trial = os.environ.get("PR", "").strip().lstrip("#")
    if trial:
        pr = github.pull(trial) if trial.isdigit() else None
        version = pr["base"]["ref"] if pr and pr["base"]["ref"] in versions else night.version
        reason = not_ours(github, pr, version) if pr else "no such pull request"
        if reason:
            return "none", "", [f"PR {trial}: {reason}."]
        return "judge", pr["number"], [f"Probă, cerută de un om: judec PR-ul #{pr['number']} și nu pornesc nimic."]
    if night.opened is None:
        return "none", "", [f"În afara ferestrei de noapte ({night.window}, ora României)."]

    notes, judge = [], None
    for version, pr in [(v, p) for v in versions for p in sorted(github.open_reproductions(v), key=lambda p: p["number"])]:
        reason = not_ours(github, pr, version)
        if not reason:
            state = state_of(github, pr)
            reason = not_yet(state)
            if not reason and state["last"].get("fp") == state["fp"]:
                reason = f"judecat deja ({state['last']['decision']}), nimic nou"
                if state["last"]["decision"] == "repair":
                    blocked = cannot_start(state, nights[version])
                    if not blocked:
                        return "start", pr["number"], notes + [f"Pornesc reparația hotărâtă pe #{pr['number']}."]
                    reason += f"; nu pornesc: {blocked}"
            elif not reason:
                judge = judge or pr["number"]
                continue
        notes.append(f"#{pr['number']}: {reason}")
    action, number = "judge", judge
    if not judge:
        action, number, more = plan_leftovers(github, versions)
        notes += more
        if action == "split":
            return action, number, notes
    if number and night.zeus_failures() >= zq.MAX_FAILURES:
        return "none", "", notes + [f"#{number} așteaptă, dar două rulări ale mele au picat în noaptea asta."]
    if number:
        return action, number, notes + [f"Judec {'PR-ul' if judge else 'ce a rămas din'} #{number}."]
    return "none", "", notes + ["Nimic de judecat și nicio reparație de pornit."]


def version_of(github, action, number):
    """The version branch of what plan chose: the next jobs check it out and get it as VERSION."""
    versions = versions_of_env()
    if action in ("judge", "start"):
        return github.pull(number)["base"]["ref"]
    if action in ("leftover", "split"):
        return left_version(merged_for(github, number), versions)
    return versions[0]


def said(items):
    return [{"author": author(i), "at": i.get("created_at") or i.get("submitted_at"), "state": i.get("state"),
             "path": i.get("path"), "text": cut(i.get("body"))}
            for i in items if (i.get("body") or "").strip()]


def without_unanswered(comments, heard):
    """The comments, without Zeus's decisions nobody answered: reading his own old verdict he
    repeats it, mistake included. One that <heard> accepts an answer to stays, as its question."""
    kept, answered = [], False
    for comment in reversed(comments):
        if author(comment) == ZEUS and DECISION.match(comment.get("body") or ""):
            if answered:
                kept.append(comment)
            answered = False
            continue
        answered = answered or heard(comment)
        kept.append(comment)
    return kept[::-1]


def by_a_person(comment):
    return not (author(comment) or "[bot]").endswith("[bot]")


def save_diff(github, number, folder, size=80000):
    """The diff of a PR in <folder>/diffs/<number>.diff; its files, for context.json."""
    files = github.files(number)
    os.makedirs(os.path.join(folder, "diffs"), exist_ok=True)
    with open(os.path.join(folder, "diffs", f"{number}.diff"), "w") as handle:
        handle.write(cut("\n".join(f"### {f['filename']} ({f['status']})\n{f.get('patch') or '(no text diff)'}" for f in files), size))
    return [f["filename"] for f in files]


def context(github, number, folder):
    """Everything Zeus reads besides the code, as data, in <folder>: context.json and the diffs."""
    pr = github.pull(number)
    state = state_of(github, pr)
    issue = github.issue(state["issue"])
    version = pr["base"]["ref"]
    module = zq.module_of(issue["title"])
    phase = phase_of(github.files(number), state["issue"])
    linked = {o["number"] for o in state["others"]}
    same_module = [p for p in github.open_pulls()
                   if module and p["number"] not in linked | {number} and p["base"]["ref"] == version
                   and re.search(rf"\b{re.escape(module)}\b", p["title"])]
    data = {
        "repository": github.repo,
        "version": version,
        "previous_version": os.environ.get("PREVIOUS") or None,
        "module": module,
        "phase": phase,
        "allowed_decisions": list(ALLOWED[phase]),
        "repairs_done": repairs_done(state["comments"]),
        "max_repairs": MAX_REPAIRS,
        "issue": {"number": issue["number"], "title": issue["title"], "labels": sorted(labels_of(issue)),
                  "opened": issue["created_at"], "text": cut(issue.get("body"), 20000),
                  "comments": said(state["issue_comments"])},
        "pr": {"number": number, "title": pr["title"], "labels": sorted(labels_of(pr)),
               "text": cut(pr.get("body"), 20000), "files": save_diff(github, number, folder),
               "comments": said(without_unanswered(state["comments"], lambda c: by_a_person(c) or author(c) == HEFAISTOS)),
               "reviews": said(state["reviews"]),
               "line_comments": said(github.review_comments(number))},
        "prs_that_mention_the_issue": [
            {"number": o["number"], "title": o["title"], "state": o["state"], "draft": bool(o.get("draft")),
             "merged": bool((o.get("pull_request") or {}).get("merged_at")), "opened": o.get("created_at"),
             "last_change": o.get("updated_at"), "labels": sorted(labels_of(o)), "text": cut(o.get("body"), 3000),
             "comments": said(github.comments(o["number"]))[-10:], "reviews": said(github.reviews(o["number"]))[-5:],
             "files": save_diff(github, o["number"], folder)} for o in state["others"][:8]],
        "other_open_prs_of_the_module_without_those_above": [
            {"number": p["number"], "title": p["title"], "text": cut(p.get("body"), 1500),
             "files": [f["filename"] for f in github.files(p["number"])[:60]]} for p in same_module[:8]],
        "other_open_bugs_of_the_module": [
            {"number": i["number"], "title": i["title"], "text": cut(i.get("body"), 1500)}
            for i in github.open_issues_of(module, version) if i["number"] != issue["number"]][:15],
        "past_prs_of_hefaistos": [
            {"number": p["number"], "title": p["title"], "state": p["state"], "merged": bool(p.get("merged_at")),
             "zeus": last_decision(github.comments(p["number"])).get("decision")}
            for p in github.hefaistos_pulls()[:20] if p["number"] != number],
    }
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "context.json"), "w") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    # What he judged: apply posts nothing when the PR changed meanwhile.
    with open(os.path.join(folder, "judged.json"), "w") as handle:
        json.dump({"pr": number, "fp": state["fp"], "phase": phase, "previous": data["previous_version"]}, handle)


def leftover_context(github, number, folder):
    """What Zeus reads before he says what is left of an issue."""
    issue, merged = github.issue(number), merged_for(github, number)
    state = left_state(github, number, merged)
    version = left_version(merged, versions_of_env())
    modules = {zq.module_of(issue["title"])}
    data = {
        "repository": github.repo,
        "version": version,
        "allowed_decisions": list(lo.DECISIONS),
        "max_cases": lo.MAX_CASES,
        "suites_where_cases_can_be_opened": list(lo.SUITES),
        "issue": {"number": number, "title": issue["title"], "labels": sorted(labels_of(issue)), "opened": issue["created_at"],
                  "text": cut(issue.get("body"), 20000),
                  "comments": said(without_unanswered(state["comments"], by_a_person))},
        "merged_fixes": [
            {"number": p["number"], "title": p["title"], "merged": p["merged_at"], "text": cut(p.get("body"), 20000),
             "comments": said(github.comments(p["number"])), "reviews": said(github.reviews(p["number"])),
             "files": save_diff(github, p["number"], folder)} for p in merged],
        "other_prs_that_mention_the_issue": [
            {"number": o["number"], "title": o["title"], "state": o["state"], "text": cut(o.get("body"), 3000),
             "files": save_diff(github, o["number"], folder)}
            for o in related(github, number, 0) if o["number"] not in {p["number"] for p in merged}][:8],
        "other_open_bugs_of_the_module": [
            {"number": i["number"], "title": i["title"], "text": cut(i.get("body"), 1500)}
            for m in modules if m for i in github.open_issues_of(m, version) if i["number"] != number][:15],
    }
    with open(os.path.join(folder, "context.json"), "w") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(folder, "judged.json"), "w") as handle:
        json.dump({"issue": number, "fp": state["fp"]}, handle)


def apply_leftover(github, number, folder):
    """Write on the issue what is left of it. Nothing is opened before a person accepts."""
    with open(os.path.join(folder, "judged.json")) as handle:
        judged = json.load(handle)
    with open(os.path.join(folder, "decision.json")) as handle:
        data = json.load(handle)
    issue, state = github.issue(number), left_state(github, number, merged_for(github, number))
    if judged.get("issue") != number or issue["state"] != "open" or judged["fp"] != state["fp"]:
        return [f"#{number} s-a schimbat între timp: nu scriu nimic, îl reiau la rularea următoare."]
    listed = si.read(os.path.join(folder, "sites.json"), {}).get("sites") or []
    wrong = lo.problem(data) or "\n".join(si.missing(listed, data))
    if wrong:
        sys.exit(wrong)
    cases = lo.kept(data["cases"], clean) if data["decision"] == "cases" else []
    stored = {"decision": data["decision"], "fp": state["fp"], "cases": cases}
    # ">" escaped, so no text of a case can close the HTML comment.
    head = f"{MARKER}\n<!-- zeus-decision {json.dumps(stored).replace('>', chr(92) + 'u003e')} -->"
    text = lo.body(data, cases, clean, listed)
    github.comment(number, f"{head}\n{text}\n\n{lo.footer(data['decision'])}", os.environ["DISPATCH_TOKEN"])
    return [f"#{number}: **{data['decision']}**, {len(cases)} cazuri propuse. {clean(data['reason'])}"]


def split_cases(github, number):
    """Open the accepted cases. The label comes off last, so a run that fails is taken again."""
    issue = github.issue(number)
    state = left_state(github, number, merged_for(github, number))
    if issue["state"] != "open" or not accepted(github, issue, state):
        return [f"#{number}: cazurile nu mai sunt acceptate, nu deschid nimic."]
    version = os.environ.get("VERSION", "19.0")
    lines = lo.split(github, f"{github.repo}#{number}", version, state["last"]["cases"])
    token = os.environ["DISPATCH_TOKEN"]
    github.comment(number, f"{MARKER}\n**Zeus: the accepted cases.**\n\n" + "\n".join(lines)
                   + "\n\nThis issue can be closed: the rest is followed there.", token)
    github.remove_label(number, lo.ACCEPT, token)
    return lines


def clean(value, size=4000):
    """Claude's text: no HTML comment (our markers), nobody mentioned."""
    text = cut(str(value or "").strip(), size).replace("<!--", "&lt;!--")
    return re.sub(r"(?<![\w`])@(?=\w)", "@​", text)


def read_decision(folder, phase):
    with open(os.path.join(folder, "decision.json")) as handle:
        data = json.load(handle)
    if data.get("decision") not in ALLOWED[phase] or not str(data.get("reason") or "").strip():
        sys.exit(f"not a decision for phase {phase}: {data.get('decision')!r}")
    needs = {"repair": "guidance", "ask": "question", "elsewhere": "where"}.get(data["decision"])
    if needs and not str(data.get(needs) or "").strip():
        sys.exit(f"decision {data['decision']} without {needs}")
    return data


def previously(data, version):
    """How the bug stands on the previous version, as a section; "" when there is none to compare."""
    if not version:
        return ""
    found = data.get("previous") if isinstance(data.get("previous"), dict) else {}
    heading, why = PREVIOUSLY.get(str(found.get("state"))), str(found.get("reason") or "").strip()
    if not heading or not why:
        return f"## On {version}\nZeus did not say whether the bug is there too: to be checked by a person."
    return f"## On {version}\n**{heading[0].upper() + heading[1:]}.** {clean(why)}"


def body_of(data, fp, footer, previous=None):
    head = json.dumps({"decision": data["decision"], "fp": fp})
    parts = [f"{MARKER}\n<!-- zeus-decision {head} -->\n**Zeus: {HEADINGS[data['decision']]}.** {clean(data['reason'])}"]
    parts += [f"## {name}\n{clean(data[key])}" for name, key in (
        ("For Hefaistos", "guidance"), ("To decide", "question"), ("Where", "where"), ("What to check", "check"),
    ) if str(data.get(key) or "").strip()]
    return "\n\n".join(parts + [p for p in [previously(data, previous)] if p] + [footer])


def apply(github, number, folder, now):
    """Post the decision and, when every limit allows it, start the repair."""
    with open(os.path.join(folder, "judged.json")) as handle:
        judged = json.load(handle)
    pr = github.pull(number)
    night = Night(github, now)
    if judged["pr"] != number or not_ours(github, pr, night.version):
        sys.exit(f"#{number} is not the PR that was judged, or it is no longer his")
    state = state_of(github, pr)
    trial = bool(os.environ.get("PR", "").strip())
    if state["fp"] != judged["fp"] or (state["last"].get("fp") == state["fp"] and not trial):
        return [f"#{number} s-a schimbat între timp sau e deja judecat: nu scriu nimic, îl reiau la rularea următoare."]
    data = read_decision(folder, phase_of(github.files(number), state["issue"]))
    start = False
    if data["decision"] == "repair" and repairs_done(state["comments"]) >= MAX_REPAIRS:
        data.update(decision="ask", question=f"Hefaistos already tried {MAX_REPAIRS} times. Repair it by hand, or tell "
                                             "him what to do differently and start it yourself.")
    footer = "---\n*Zeus, the coordinator of the agents. "
    if data["decision"] == "repair":
        blocked = "probă cerută de un om" if trial else cannot_start(state, night)
        proposal = trial or night.proposes_only()
        start = not blocked
        if start:
            footer += "The repair starts now; a person reads the fix and merges it.*"
        elif proposal:
            footer += f"A proposal: if you agree, set the label `{LABEL}` and Hefaistos starts.*"
        else:
            footer += f"The repair starts by itself when the night allows it; the label `{LABEL}` starts it now.*"
    elif data["decision"] == "ask":
        footer += "Answer in a comment here; he looks again the next night.*"
    else:
        footer += "The merge is a person's.*"
    token = os.environ["DISPATCH_TOKEN"]
    github.comment(number, body_of(data, state["fp"], footer, judged.get("previous")), token)
    lines = [f"#{number}: **{data['decision']}**. {clean(data['reason'])}"]
    if start:
        begin(github, night, number, token)
        lines.append("Am pornit reparația.")
    elif data["decision"] == "repair":
        lines.append(f"Nu am pornit reparația: {blocked}.")
    return lines


def begin(github, night, number, token):
    github.dispatch_repair(night.workflow, os.environ.get("REF", night.version), number, token)
    zq.wait_listed(github, night.workflow, int(os.environ.get("DISPATCH_WAIT", "60")))


def start(github, number, now):
    """A repair decided earlier; every limit is checked again."""
    night = Night(github, now)
    pr = github.pull(number)
    state = state_of(github, pr)
    if not_ours(github, pr, night.version) or state["last"].get("decision") != "repair" or state["last"].get("fp") != state["fp"]:
        return [f"#{number} s-a schimbat între timp: nu pornesc nimic."]
    blocked = cannot_start(state, night)
    if blocked:
        return [f"#{number}: nu pornesc, {blocked}."]
    begin(github, night, number, os.environ["DISPATCH_TOKEN"])
    return [f"Am pornit reparația hotărâtă pe #{number}."]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    github = GitHub(os.environ["REPO"], os.environ["GITHUB_TOKEN"])
    now = datetime.datetime.fromisoformat(os.environ["NOW"]) if os.environ.get("NOW") else datetime.datetime.now(datetime.timezone.utc)
    number = int(os.environ.get("PLANNED") or 0)
    if argv[0] == "context":
        return context(github, number, argv[1])
    if argv[0] == "leftover-context":
        return leftover_context(github, number, argv[1])
    if argv[0] == "plan":
        action, number, lines = plan(github, now)
        zq.write("GITHUB_OUTPUT", f"action={action}\nnumber={number}\nversion={version_of(github, action, number)}\n")
    elif argv[0] == "start":
        lines = start(github, number, now)
    elif argv[0] == "apply":
        lines = apply(github, number, argv[1], now)
    elif argv[0] == "leftover-apply":
        lines = apply_leftover(github, number, argv[1])
    elif argv[0] == "split":
        lines = split_cases(github, number)
    else:
        sys.exit(f"unknown command {argv[0]}")
    text = "\n".join(["## Zeus: reparațiile lui Hefaistos", ""] + [f"- {line}" for line in lines]) + "\n"
    print(text)
    zq.write("GITHUB_STEP_SUMMARY", text)


if __name__ == "__main__":
    main()

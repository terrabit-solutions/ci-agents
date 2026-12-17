#!/usr/bin/env python3
"""Zeus comes back to an issue after a fix that covered only a part of it.

Used by repair.py (plan, context, apply, split). An issue is left over when a PR of Hefaistos for
it was merged and the issue is still open: the queue never looks at it again, because Hefaistos
already tried it. Zeus reads the issue, the fix and the code again and writes on the issue what is
left, as separate cases, one per module and behaviour (terrabit-claude, ci-agents/zeus/REVENIRE.md).

He only proposes. A person accepts with the label ACCEPT on the issue; then the script, without
Claude, opens one issue per case, with "bug" and the version, so that Hefaistos has to show each
with a failing test before anybody repairs it. Only in SUITES, the private suites of the
organization: for any other repository the case stays in the comment, for a person.
"""

import json
import re

ACCEPT = "accepta"
OWNER = "terrabit-solutions"
SUITES = ("bitshop", "bitshop_ent", "bitshop_delivery", "bitshop_edi", "bitshop_marketplace", "bitshop_vendor", "l10n_ro_ent")
MAX_CASES = 6
MIN_PATHS = 3
DECISIONS = ("cases", "ask", "done")
HEADINGS = {
    "cases": "a part of this issue is still open",
    "ask": "a person has to decide what is left of this issue",
    "done": "nothing is left of this issue, it can be closed",
}
FIELDS = ("repo", "module", "title", "behaviour", "where", "trigger")


def problem(data):
    """Why the decision is not usable, or None."""
    if data.get("decision") not in DECISIONS or not str(data.get("reason") or "").strip():
        return f"not a decision for what is left: {data.get('decision')!r}"
    if data["decision"] == "ask" and not str(data.get("question") or "").strip():
        return "ask without question"
    if data["decision"] == "done":
        # "Nothing is left" closes the matter: he has to show which paths he followed.
        paths = [p for p in data.get("paths") or [] if isinstance(p, dict)
                 and re.search(r"\.(py|xml|js):\d+", str(p.get("where") or "")) and str(p.get("why") or "").strip()]
        if len(paths) < MIN_PATHS:
            return f"done needs at least {MIN_PATHS} followed paths, each with file:line and why it is right"
    if data["decision"] != "cases":
        return "done with cases" if data["decision"] == "done" and data.get("cases") else None
    cases = data.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES:
        return f"cases must hold 1 to {MAX_CASES} cases"
    for case in cases:
        missing = [f for f in FIELDS if not str((case or {}).get(f) or "").strip()]
        if missing:
            return f"a case without {', '.join(missing)}"
        if not re.fullmatch(r"[a-z0-9_]+", case["module"]) or not re.fullmatch(r"[A-Za-z0-9_.-]+", case["repo"]):
            return f"not a module or a repository: {case['repo']}/{case['module']}"
    return None


def kept(cases, clean):
    """The cases as they are stored and published, with Claude's text cleaned."""
    result = []
    for case in cases:
        item = {field: clean(case[field], 1500) for field in FIELDS}
        item["title"] = " ".join(item["title"].split())[:150]
        item["priority"] = case.get("priority") if case.get("priority") in ("P1", "P2", "P3") else "P3"
        item["source"] = "the issue" if case.get("source") == "issue" else "found by Zeus in the code"
        item["accounting"] = bool(case.get("accounting"))
        result.append(item)
    return result


def details(case):
    return (f"{case['behaviour']}\n\n- **Where:** {case['where']}\n- **Trigger:** {case['trigger']}\n"
            f"- **Comes from:** {case['source']}, not proven by a test yet")


def body(data, cases, clean, listed=()):
    """The readable part of the comment on the issue."""
    parts = [f"**Zeus: {HEADINGS[data['decision']]}.** {clean(data['reason'])}"]
    for index, case in enumerate(cases, 1):
        by_hand = "" if case["repo"] in SUITES else " (another repository: to be opened by hand)"
        parts.append(f"### {index}. `{case['module']}`, {case['repo']}{by_hand}: {case['title']}\n"
                     f"{case['priority']}. {details(case)}")
    dismissed = [d for d in data.get("dismissed") or [] if isinstance(d, dict) and d.get("claim")]
    if dismissed:
        parts.append("### Not a bug, or already covered\n" + "\n".join(
            f"- {clean(d['claim'], 500)}: {clean(d.get('why'), 700)}" for d in dismissed[:10]))
    paths = [p for p in data.get("paths") or [] if isinstance(p, dict) and p.get("where")]
    if paths:
        parts.append("<details><summary>The paths he followed</summary>\n\n" + "\n".join(
            f"- {clean(p['where'], 300)}: {clean(p.get('why'), 500)}" for p in paths[:25]) + "\n</details>")
    if listed:
        answers = {a.get("id"): a for a in data.get("sites") or [] if isinstance(a, dict)}
        parts.append(f"<details><summary>The {len(listed)} places the script listed, all judged</summary>\n\n" + "\n".join(
            f"- `{s['where']}`: {'**case ' + str(answers[s['id']]['case']) + '**, ' if answers[s['id']]['case'] else ''}"
            f"{clean(answers[s['id']]['why'], 300)}" for s in listed) + "\n</details>")
    if str(data.get("question") or "").strip():
        parts.append(f"### To decide\n{clean(data['question'])}")
    return "\n\n".join(parts)


def footer(decision):
    text = {
        "cases": f"A proposal: the label `{ACCEPT}` on this issue opens one issue for each case, and Hefaistos tries to "
                 "reproduce each. To leave one out, or to change it, answer in a comment instead; he looks again the next night.",
        "ask": "Answer in a comment here; he looks again the next night.",
        "done": "A person closes the issue.",
    }[decision]
    return f"---\n*Zeus, the coordinator of the agents. {text}*"


def case_marker(origin, index):
    return f"<!-- zeus-case {origin}/{index} -->"


def new_issue(case, origin, index, version):
    """The issue of one case, for the API."""
    title = re.sub(rf"^(\[[^\]]*\]\s*)*({re.escape(case['module'])}:\s*)?", "", case["title"])
    labels = ["bug", version, case["priority"]] + (["needs-pacioli"] if case["accounting"] else [])
    return {
        "title": f"[{case['module']}] {title}",
        "labels": labels,
        "body": f"{case_marker(origin, index)}\nSplit by Zeus from {origin}, accepted by a person.\n\n{details(case)}",
    }


def split(github, origin, version, cases):
    """Open the issue of each case, once; the lines of the comment that says so."""
    lines = []
    for index, case in enumerate(cases, 1):
        name = f"{index}. `{case['module']}`"
        repo = f"{OWNER}/{case['repo']}"
        if case["repo"] not in SUITES:
            lines.append(f"- {name}: to be opened by hand in `{case['repo']}`.")
            continue
        if not github.module_in(repo, case["module"], version):
            lines.append(f"- {name}: not opened, there is no such module in `{case['repo']}` on {version}.")
            continue
        marker = case_marker(origin, index)
        found = next((i for i in github.bugs_of(repo, version) if marker in (i.get("body") or "")), None)
        found = found or github.create_issue(repo, new_issue(case, origin, index, version))
        lines.append(f"- {name}: {found['html_url']}")
    return lines

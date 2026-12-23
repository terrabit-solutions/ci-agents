#!/usr/bin/env python3
"""Hefaistos's outcome on GitHub, with the Hefaistos Terrabit app token.

    python3 -I hefaistos/publish.py <result_dir>

Runs on an agents runner, never where the suite's code ran. From <result_dir>/result.json
(written by check_result.py) it:
  reproduced      commits the test files on <version>-repro-<issue> (Git Data API, on top
                  of the version branch; the branch is created, or reset while it holds only
                  the reproduction: with any other commit, a fix say, it is left as it is and
                  only a comment is posted), opens a draft PR
                  (Argus leaves a [REPRO] a draft: its tests fail until the
                  fix is in) and comments on the issue with the link;
  not_reproduced  comments on the issue what was tried and what data is missing;
  odoo_bug        comments that the fault is in standard Odoo, with the test, no PR.
"needs-pacioli" goes on the issue (and the PR) when the report flags accounting or VAT.
Without result.json (the job failed) it posts a short technical-failure comment, marked
with TECHNICAL: zeus/queue.py does not count the first one as a try.

It never writes to 18.0, 19.0 or 20.0: the only ref it touches matches ^\\d+\\.0-repro-\\d+$.
The paths of result.json are checked again here (path_problem): the runner that wrote them
ran the suite's code.

Environment: GH_TOKEN, GITHUB_REPOSITORY, NUMBER, VERSION, RUN_URL, ASSISTED_BY.
"""

import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GH_TOKEN"]
NUMBER = int(os.environ["NUMBER"])
VERSION = os.environ["VERSION"]
RUN_URL = os.environ["RUN_URL"]
ASSISTED_BY = os.environ.get("ASSISTED_BY", "Claude Opus 5.5")
MARKER = "<!-- hefaistos -->"
TECHNICAL = "<!-- hefaistos-technical -->"
FOOTER = f"\n\n---\n*Hefaistos, [run]({RUN_URL})*\n"


def api(method, path, payload=None, allow=()):
    request = urllib.request.Request(
        "https://api.github.com/" + path.lstrip("/"),
        method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + TOKEN,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as error:
        if error.code in allow:
            return None
        sys.exit(f"GitHub {method} {path}: {error.code} {error.read().decode()[:500]}")


def create_tree(base_tree, tree):
    """The tree's sha. GitHub can answer 422 "not a valid blob" for a blob it has just made
    (bitshop, run 49952369492: the same call passed minutes later), so it is asked again."""
    payload = {"base_tree": base_tree, "tree": tree}
    for pause in (3, 10, 30):
        created = api("POST", f"repos/{REPO}/git/trees", payload, allow=(422,))
        if created:
            return created["sha"]
        time.sleep(pause)
    return api("POST", f"repos/{REPO}/git/trees", payload)["sha"]


def comment(body):
    api("POST", f"repos/{REPO}/issues/{NUMBER}/comments", {"body": f"{MARKER}\n{body}{FOOTER}"})


def add_labels(number, labels):
    api("POST", f"repos/{REPO}/issues/{number}/labels", {"labels": labels})


def bullets(items):
    return "\n".join(f"- {item}" for item in items if str(item).strip()) or "- (none reported)"


def details(summary, text, lang=""):
    fence = "````" if "```" in text else "```"
    return f"<details><summary>{summary}</summary>\n\n{fence}{lang}\n{text}\n{fence}\n</details>"


def path_problem(path, module):
    """Why a reproduction may not publish this path, or None. The runner that wrote the
    result ran the suite's code, so what check_result.py allowed there is checked again."""
    if (isinstance(path, str) and re.fullmatch(r"[A-Za-z0-9_./@+-]+", path) and ".." not in path.split("/")
            and re.fullmatch(r"[A-Za-z0-9_]+", str(module))
            and path.startswith(f"{module}/tests/") and path.endswith(".py")):
        return None
    return f"change outside {module}/tests/ (or not a .py file): {path!r}"


def checked_files(result_dir, result):
    """The files of the result, or the end of the run when one of them may not be published."""
    files = result.get("files")
    if not isinstance(files, list):
        sys.exit("refusing to publish: result.json has no list of files")
    refused = [p for p in (path_problem(path, result.get("module")) for path in files) if p]
    refused += [f"not a plain file: {path}" for path in files if not refused
                and (os.path.islink(os.path.join(result_dir, "files", path))
                     or not os.path.isfile(os.path.join(result_dir, "files", path)))]
    if refused:
        sys.exit(f"refusing to publish: {refused}")
    return files


def only_reproduction(branch):
    """Does the branch hold nothing but the reproduction? A merge of the version branch (the
    repair's gate makes one) is no work either; a fix, or anything a person pushed, is."""
    compared = api("GET", f"repos/{REPO}/compare/{urllib.parse.quote(VERSION)}...{urllib.parse.quote(branch)}")
    commits = compared.get("commits") or []
    if compared.get("ahead_by", 0) > len(commits):
        return False
    return all(len(c.get("parents") or []) > 1 or c["commit"]["message"].startswith("[REPRO]") for c in commits)


def test_code(result_dir, result):
    parts = []
    for path in result["files"]:
        with open(os.path.join(result_dir, "files", path), errors="replace") as handle:
            parts.append(details(f"<code>{path}</code>", handle.read().rstrip(), "python"))
    return "\n\n".join(parts)


def push_branch(result_dir, result, message):
    """The branch and the new commit's sha; the sha is None when the branch was left as it is."""
    branch = f"{VERSION}-repro-{NUMBER}"
    if not re.fullmatch(r"\d+\.0-repro-\d+", branch):
        sys.exit(f"refusing to write the ref {branch}")
    ref = f"heads/{branch}"
    exists = bool(api("GET", f"repos/{REPO}/git/ref/{ref}", allow=(404,)))
    if exists and not only_reproduction(branch):
        return branch, None
    base = api("GET", f"repos/{REPO}/git/ref/heads/{urllib.parse.quote(VERSION)}")["object"]["sha"]
    base_tree = api("GET", f"repos/{REPO}/git/commits/{base}")["tree"]["sha"]
    tree = []
    for path in result["files"]:
        with open(os.path.join(result_dir, "files", path), "rb") as handle:
            content = base64.b64encode(handle.read()).decode()
        blob = api("POST", f"repos/{REPO}/git/blobs", {"content": content, "encoding": "base64"})
        tree.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    new_tree = create_tree(base_tree, tree)
    commit = api("POST", f"repos/{REPO}/git/commits",
                 {"message": message, "tree": new_tree, "parents": [base]})
    if exists:
        api("PATCH", f"repos/{REPO}/git/refs/{ref}", {"sha": commit["sha"], "force": True})
    else:
        api("POST", f"repos/{REPO}/git/refs", {"ref": f"refs/{ref}", "sha": commit["sha"]})
    return branch, commit["sha"]


def main():
    result_dir = sys.argv[1]
    path = os.path.join(result_dir, "result.json")
    if not os.path.isfile(path):
        comment(f"{TECHNICAL}\n"
                "Hefaistos could not finish the reproduction (technical failure of the job, "
                "not a verdict on the bug). See the run; set `repro` to try again.")
        return
    result = json.load(open(path))
    result["files"] = checked_files(result_dir, result)
    report = result.get("report") or {}
    module = result["module"]
    verdict = result["verdict"]
    accounting = bool(report.get("accounting"))
    summary = (report.get("summary") or "").strip()
    log = details("Last test run", result.get("log_excerpt", ""))
    # Also on the issue: the repair rewrites the PR's description, and Zeus reads them later.
    others = report.get("other_paths") or []
    others = f"## Other paths, seen in the code and not tested\n{bullets(others)}\n\n" if isinstance(others, list) and others else ""

    if verdict == "unchecked":
        comment(f"{TECHNICAL}\n"
                "Hefaistos reproduced the bug, but his test does not pass the pre-commit hooks of the suite, "
                "so nothing was pushed. Set `repro` to try again.\n\n"
                f"{details('pre-commit', result.get('checks') or '')}\n\n{test_code(result_dir, result)}")
    elif verdict == "reproduced":
        title = (summary or f"reproduce #{NUMBER}")[:120]
        message = (f"[REPRO] {module}: {title}\n\n"
                   f"Test that reproduces #{NUMBER}; it fails until the bug is fixed.\n\n"
                   f"Refs #{NUMBER}\n\nAssisted-by: {ASSISTED_BY}")
        if not result["files"]:
            sys.exit("refusing to publish: a reproduction without a test file")
        branch, sha = push_branch(result_dir, result, message)
        owner = REPO.split("/")[0]
        existing = api("GET", f"repos/{REPO}/pulls?state=open&head={owner}:{urllib.parse.quote(branch)}")
        if sha is None:
            where = existing[0]["html_url"] if existing else f"branch `{branch}`"
            comment(f"Reproduced again, but `{branch}` holds more than the reproduction (a fix, or commits "
                    f"of a person), so it was left as it is: {where}. To have the test rewritten, close the "
                    f"PR and delete the branch, then set `repro` again.\n\n"
                    f"{report.get('demonstrates') or summary}\n\n{test_code(result_dir, result)}")
            if accounting:
                add_labels(NUMBER, ["needs-pacioli"])
            print("reproduced: branch kept, it holds other commits")
            return
        body = (
            f"Reproduces #{NUMBER} with a failing test. **Only the test, not the fix**: the tests "
            f"of this PR fail until the fix is added on this branch.\n\n"
            f"## What the test shows\n{report.get('demonstrates') or summary}\n\n"
            f"## Suspected code\n{report.get('suspect') or '(not reported)'}\n\n{others}"
            f"## Test\n`{', '.join(result['files'])}`, class `TestRepro{NUMBER}`. "
            f"Last run on `{VERSION}`: {result['outcome']} ({result['detail']}).\n\n"
            f"{log}\n\nRefs #{NUMBER}\n\nAssisted-by: {ASSISTED_BY}"
        )
        if existing:
            pr = existing[0]
            api("PATCH", f"repos/{REPO}/pulls/{pr['number']}", {"body": body})
        else:
            pr = api("POST", f"repos/{REPO}/pulls", {
                "title": f"[{VERSION}][REPRO] {module}: {title}"[:200],
                "head": branch, "base": VERSION, "body": body, "draft": True,
            })
        if accounting:
            add_labels(pr["number"], ["needs-pacioli"])
        comment(f"Reproduced: {pr['html_url']} (draft, test only, commit {sha[:10]}).\n\n"
                f"{report.get('demonstrates') or summary}\n\n{others}".rstrip())
    elif verdict == "odoo_bug":
        comment(
            f"**Odoo standard bug**: Hefaistos traced the behaviour to standard Odoo code, "
            f"not to `{module}`. No fix and no PR from here.\n\n"
            f"## Where\n{report.get('odoo_location') or '(not reported)'}\n\n"
            f"## Why\n{report.get('demonstrates') or summary}\n\n"
            f"Last run of the test: {result['outcome']} ({result['detail']}).\n\n"
            f"{test_code(result_dir, result)}\n\n{log}"
        )
    else:
        problems = result.get("problems") or []
        comment(
            f"**Not reproduced** on `{VERSION}`: the test did not fail "
            f"(last run: {result['outcome']}, {result['detail']}).\n\n"
            f"## What was tried\n{bullets(report.get('tried') or [summary])}\n\n"
            f"## Data that would help\n{bullets(report.get('data_needed') or [])}\n\n"
            + (f"## Checks\n{bullets(problems)}\n\n" if problems else "")
            + f"{test_code(result_dir, result)}\n\n{log}"
        )
    if accounting:
        add_labels(NUMBER, ["needs-pacioli"])
    print(f"{verdict}: done")


if __name__ == "__main__":
    main()

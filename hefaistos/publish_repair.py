#!/usr/bin/env python3
"""The outcome of Hefaistos's repair on its pull request, with the Hefaistos Terrabit app token.

    python3 -I hefaistos/publish_repair.py <result_dir>

Runs on an agents runner, never where the suite's code ran. From <result_dir>/result.json
(check_repair.py):
  fixed           one commit on top of the PR's head, the very commit that was tested (never
                  forced: when the branch moved meanwhile, only a comment), the PR's title and
                  description, a comment. With the [FIX] title Argus marks it ready after a clean
                  review; a person reads it and merges;
  anything else   a comment with the reason and, when there is one, the diff. No push.
The label "repara" comes off in every case, so it can be set again.

Comments go only on the PR: those on the issue are read by Zeus and Tibi as verdicts of the
reproduction. Environment: as publish.py, with PR and HEAD (the tested commit).
"""

import base64
import json
import os
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_repair import path_problem  # noqa: E402
from publish import ASSISTED_BY, FOOTER, MARKER, NUMBER, REPO, TECHNICAL, VERSION, add_labels, api, bullets, create_tree, details  # noqa: E402

PR = int(os.environ["PR"])
HEAD = os.environ["HEAD"]
BRANCH = f"{VERSION}-repro-{NUMBER}"
LABEL = "repara"


def comment(body):
    api("POST", f"repos/{REPO}/issues/{PR}/comments", {"body": f"{MARKER}\n{body}{FOOTER}"})


def push(result_dir, result, message):
    """The fix as one commit on the tested head; its sha, or None when the branch moved."""
    if not re.fullmatch(r"\d+\.0-repro-\d+", BRANCH):
        sys.exit(f"refusing to write the ref {BRANCH}")
    # The runner that wrote the result ran the suite's code: its paths are checked again here.
    refused = [p for p in (path_problem(path, result["module"], result.get("generated") or ()) for path in result["files"]) if p]
    if refused or not result["files"]:
        sys.exit(f"refusing to publish: {refused or 'no files'}")
    ref = f"heads/{urllib.parse.quote(BRANCH)}"
    if api("GET", f"repos/{REPO}/git/ref/{ref}")["object"]["sha"] != HEAD:
        return None
    tree = []
    for path in result["files"]:
        with open(os.path.join(result_dir, "files", path), "rb") as handle:
            content = base64.b64encode(handle.read()).decode()
        blob = api("POST", f"repos/{REPO}/git/blobs", {"content": content, "encoding": "base64"})
        mode = "100755" if result.get("modes", {}).get(path) == "100755" else "100644"
        tree.append({"path": path, "mode": mode, "type": "blob", "sha": blob["sha"]})
    base_tree = api("GET", f"repos/{REPO}/git/commits/{HEAD}")["tree"]["sha"]
    new_tree = create_tree(base_tree, tree)
    commit = api("POST", f"repos/{REPO}/git/commits",
                 {"message": message, "tree": new_tree, "parents": [HEAD]})
    # 422: not a fast-forward, someone pushed in between.
    if api("PATCH", f"repos/{REPO}/git/refs/{ref}", {"sha": commit["sha"], "force": False}, allow=(422,)) is None:
        return None
    return commit["sha"]


def main():
    result_dir = sys.argv[1]
    path = os.path.join(result_dir, "result.json")
    # First, so a failure below does not leave the label behind.
    api("DELETE", f"repos/{REPO}/issues/{PR}/labels/{LABEL}", allow=(404,))
    if not os.path.isfile(path):
        comment(f"{TECHNICAL}\nHefaistos could not finish the repair (technical failure of the job, not a verdict "
                f"on the bug). Nothing was pushed. See the run; set `{LABEL}` to try again.")
        return
    with open(path) as handle:
        result = json.load(handle)
    report = result.get("report") or {}
    module, verdict = result["module"], result["verdict"]
    # The title gets its own "[FIX] module:", whatever prefix the summary came with.
    summary = re.sub(rf"^(\[[^\]]*\]\s*)*({re.escape(module)}:\s*)?", "", str(report.get("summary") or "").strip())
    # A fix of only a part of the issue must not close it at the merge.
    remaining = str(report.get("remaining") or "").strip()
    closes = f"Refs #{NUMBER}" if remaining else f"Fixes #{NUMBER}"
    diff = details("The change he tried, not pushed", result["diff"], "diff") if result.get("diff") else ""
    log = details("Last test run", result.get("log_excerpt", ""))
    tests = (f"- `TestRepro{NUMBER}`: {result.get('repro')}\n"
             f"- all the tests of `{module}`: {result.get('module_tests')}")

    if verdict == "already_fixed":
        comment(f"The reproduction test passes on the current `{VERSION}`, without any change: the bug "
                f"looks already fixed. Nothing was pushed. Check and close #{NUMBER}.\n\n{log}")
    elif verdict == "not_started":
        comment(f"Hefaistos did not start the repair: the reproduction test is broken on the current "
                f"`{VERSION}` ({result.get('repro')}), so it proves nothing. Fix the test first.\n\n{log}")
    elif verdict == "fixed":
        title = " ".join((summary or f"fix #{NUMBER}").split())[:120]
        message = (f"[FIX] {module}: {title}\n\n{report.get('change') or ''}\n\n"
                   f"{closes}\n\nAssisted-by: {ASSISTED_BY}")
        sha = push(result_dir, result, message)
        if not sha:
            comment("The repair passed the tests, but the branch changed meanwhile, so nothing was "
                    f"pushed. Set `{LABEL}` again to redo it on the new head.\n\n{diff}")
            return
        body = (
            f"{closes}: the test that reproduces the bug, and the fix. Both written by "
            f"Hefaistos, so **a person reads the fix before it is merged**.\n\n"
            f"## Cause\n{report.get('cause') or '(not reported)'}\n\n"
            f"## Change\n{report.get('change') or summary}\n\n"
            f"## What to check\n{report.get('risk') or '(not reported)'}\n\n"
            + (f"## Still open in #{NUMBER}\n{remaining}\n\n" if remaining else "")
            + f"## Tests\nRun by the workflow after the fix, on `{VERSION}` up to date:\n{tests}\n\n"
            f"The modules that depend on `{module}` are tested at *Ready for review*.\n\n"
            f"Assisted-by: {ASSISTED_BY}"
        )
        api("PATCH", f"repos/{REPO}/pulls/{PR}",
            {"title": f"[{VERSION}][FIX] {module}: {title}"[:200], "body": body})
        if report.get("accounting"):
            add_labels(PR, ["needs-pacioli"])
        comment(f"Repaired in {sha[:10]}: {title}\n\n{tests}\n\nArgus marks the PR ready after a clean "
                "review. Read the fix before you merge it.")
    else:
        heading = {
            "needs_decision": "**Not repaired: a person has to decide first.**",
            "elsewhere": f"**Not repaired: the cause is not in `{module}`.**",
        }.get(verdict, "**Not repaired.**")
        parts = [f"{heading} Nothing was pushed."]
        if report.get("cause"):
            parts.append(f"## Cause\n{report['cause']}")
        if result.get("claimed") == "fixed":
            parts += [f"## {name}\n{report[key]}" for name, key in (("Change", "change"), ("What to check", "risk"))
                      if report.get(key)]
        if report.get("decision"):
            parts.append(f"## To decide\n{report['decision']}")
        if result.get("problems"):
            parts.append(f"## Checks that failed\n{bullets(result['problems'])}")
        if report.get("tried"):
            parts.append(f"## What was tried\n{bullets(report['tried'])}")
        parts += [f"## Tests\n{tests}", details("pre-commit", result.get("checks") or ""), diff, log]
        comment("\n\n".join(part for part in parts if part))
    print(f"{verdict}: done")


if __name__ == "__main__":
    main()

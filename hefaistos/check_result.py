#!/usr/bin/env python3
"""Hefaistos's verdict, decided by the workflow, not by Claude.

    python3 -I hefaistos/check_result.py <module> <number> <log> <out_dir>
    python3 -I hefaistos/check_result.py --changed     # the files changed so far, for run_checks.sh

Run after Claude, in the suite's checkout, once the workflow has run .hefaistos/run_test.sh
one last time (<log> is that run's log). It:
  1. checks that the only changes are under <module>/tests/ (.py files), with
     <module>/tests/test_repro_<number>.py among them;
  2. reads Claude's .hefaistos/report.json;
  3. classifies the last run: "failed" (a test of TestRepro<number> failed or raised),
     "passed" (all its tests ran and passed), "broken" (the test file does not load, or no
     test of the class ran);
  4. writes <out_dir>/result.json and copies the changed files to <out_dir>/files/.

Final verdict:
  reproduced      Claude says reproduced and the last run failed;
  odoo_bug        Claude says the fault is in standard Odoo (the test is kept in the comment);
  unchecked       reproduced, but the suite's pre-commit hooks do not pass (CHECKS_STATUS,
                  .hefaistos/checks.log of run_checks.sh): nothing is pushed;
  not_reproduced  everything else (passed, broken or Claude says so).

No verdict, and no result.json, when Claude's step failed (CLAUDE_OUTCOME=failure) and left
neither a report nor a test: that is a technical failure, not "not reproduced".
"""

import json
import os
import re
import shutil
import subprocess
import sys

VERDICTS = {"reproduced", "not_reproduced", "odoo_bug"}


def parse_status(out):
    paths = []
    entries = out.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":  # rename: the source path follows
            i += 1
        paths.append((code, path))
    return paths


def changed_paths():
    """Changes since the installation (.hefaistos/baseline holds what it left behind)."""
    out = subprocess.run(
        ["git", "status", "--porcelain", "-z", "--untracked-files=all"],
        capture_output=True, text=True, check=True,
    ).stdout
    try:
        baseline = set(parse_status(open(".hefaistos/baseline").read()))
    except OSError:
        baseline = set()
    return [entry for entry in parse_status(out) if entry not in baseline]


def checks_problem():
    """What the suite's pre-commit hooks still complain about, or "" (run_checks.sh)."""
    if os.environ.get("CHECKS_STATUS", "0") == "0":
        return ""
    try:
        with open(".hefaistos/checks.log", errors="replace") as handle:
            lines = [line for line in handle.read().splitlines() if not line.endswith(("Passed", "Skipped"))]
    except OSError:
        lines = []
    return "\n".join(lines)[-4000:].strip() or "pre-commit could not run"


def classify(log_text, number):
    cls = f"TestRepro{number}"
    if re.search(r"(SyntaxError|ImportError|ModuleNotFoundError|IndentationError)\b", log_text) and \
            f"test_repro_{number}" in log_text:
        return "broken", "the test file does not load"
    errors = re.findall(rf"(FAIL|ERROR): (?:Subtest )?{cls}\.(\w+)", log_text)
    if errors:
        return "failed", ", ".join(sorted({f"{kind} {name}" for kind, name in errors}))
    # A failure outside the class (setUpClass, module install) is not a reproduction.
    if re.search(r"(FAIL|ERROR): ", log_text):
        return "broken", "an error outside the reproduction tests"
    stats = re.findall(r"(\d+) failed, (\d+) error\(s\) of (\d+) tests", log_text)
    ran = sum(int(total) for _f, _e, total in stats)
    if not ran:
        return "broken", "no test of the class ran"
    return "passed", f"{ran} test(s) passed"


def main():
    if sys.argv[1] == "--changed":
        print("\n".join(path for code, path in changed_paths()
                        if "D" not in code and not path.startswith((".hefaistos/", ".ci-agents/"))))
        return
    module, number, log_path, out_dir = sys.argv[1:5]
    test_file = f"{module}/tests/test_repro_{number}.py"
    if os.environ.get("CLAUDE_OUTCOME") == "failure" and not os.path.exists(test_file) \
            and not os.path.exists(".hefaistos/report.json"):
        print("technical failure: Claude's step failed, no report and no test; no verdict")
        return
    os.makedirs(os.path.join(out_dir, "files"), exist_ok=True)
    problems = []

    allowed = []
    for code, path in changed_paths():
        if path.startswith(".hefaistos/"):
            continue
        if not path.startswith(f"{module}/tests/") or not path.endswith(".py") or "D" in code \
                or os.path.islink(path):
            problems.append(f"change outside {module}/tests/ (or not a .py file): {path}")
            continue
        allowed.append(path)
    if test_file not in allowed:
        problems.append(f"{test_file} was not written")

    try:
        report = json.load(open(".hefaistos/report.json"))
    except (OSError, ValueError) as error:
        report = {}
        problems.append(f".hefaistos/report.json unreadable: {error}")
    claimed = report.get("verdict")
    if claimed not in VERDICTS:
        problems.append(f"unknown verdict in the report: {claimed!r}")

    try:
        log_text = open(log_path, errors="replace").read()
    except OSError:
        log_text = ""
    outcome, detail = classify(log_text, number) if test_file in allowed else ("broken", "no test file")

    if problems:
        verdict = "not_reproduced"
        if any(p.startswith("change outside") for p in problems):
            allowed = []  # nothing of a run that wrote outside the tests is published
    elif claimed == "odoo_bug":
        verdict = "odoo_bug"
    elif claimed == "reproduced" and outcome == "failed":
        verdict = "unchecked" if checks_problem() else "reproduced"
    else:
        verdict = "not_reproduced"
        if claimed == "reproduced":
            problems.append(f"Claude reported a reproduction, but the last run was {outcome} ({detail})")

    for path in allowed:
        dest = os.path.join(out_dir, "files", path)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(path, dest)
    lines = log_text.splitlines()
    interesting = [line for line in lines if re.search(r"(FAIL|ERROR): |Error|assert|failed, ", line)]
    excerpt = "\n".join((interesting[:40] + ["..."] + lines[-30:]) if interesting else lines[-60:])

    result = {
        "module": module,
        "number": int(number),
        "verdict": verdict,
        "claimed": claimed,
        "outcome": outcome,
        "detail": detail,
        "problems": problems,
        "files": allowed,
        "report": report,
        "log_excerpt": excerpt[-6000:],
        "checks": checks_problem(),
    }
    with open(os.path.join(out_dir, "result.json"), "w") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps({k: result[k] for k in ("verdict", "claimed", "outcome", "detail", "problems", "files")}, indent=2))


if __name__ == "__main__":
    main()

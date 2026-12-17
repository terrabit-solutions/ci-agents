#!/usr/bin/env python3
"""The verdict on Hefaistos's repair, decided by the workflow, not by Claude.

    python3 -I hefaistos/check_repair.py <module> <number> <repro_log> <repro_status> <module_log> <module_status> <out_dir>
    python3 -I hefaistos/check_repair.py --before <module> <number> <repro_log> <out_dir>
    python3 -I hefaistos/check_repair.py --failing <number> <module_log>

With --before, ahead of Claude: the test must still fail on the up to date branch. Otherwise
result.json says already_fixed (it passes) or not_started (it is broken) and Claude is not
started; the last line printed is "go" or "stop".

With --failing, also ahead of Claude: the tests of the module that fail without the repair, one
a line. FAILED_BEFORE names the file with them at the verdict.

Run after Claude, in the checkout of the reproduction PR, once the workflow has run the
reproduction test and then all the tests of the module one last time (their logs and exit
codes). A repair counts as "fixed" only when Claude says so and:
  - every change is inside <module>/, outside its tests, security and generated pages
    (path_problem, checked again by publish_repair.py where the write token is). The pages that
    run_checks.sh generated are published with it;
  - the manifest differs only by a higher version, and readme/HISTORY.md has its entry;
  - the reproduction test and all the module's tests pass, without those that failed before the
    repair too: they are named on the PR, not held against it;
  - the suite's pre-commit hooks pass on the files of the PR (run_checks.sh).
Otherwise the verdict is Claude's own refusal (needs_decision, elsewhere) or not_fixed, and
nothing is pushed: publish_repair.py comments, with the diff.

Writes <out_dir>/result.json and the changed files in <out_dir>/files/. No result.json when
Claude's step failed and left neither a report nor a change: a technical failure.
"""

import ast
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_result import changed_paths, checks_problem, classify  # noqa: E402

VERDICTS = {"fixed", "needs_decision", "elsewhere", "not_fixed"}
# What a repair may never touch, inside the module.
FORBIDDEN = (
    ("tests/", "the tests are the proof, a repair does not change them"),
    ("static/tests/", "the tests are the proof, a repair does not change them"),
    ("security/", "access rights are a person's decision"),
    ("static/description/", "generated"),
    ("README.rst", "generated"),
    ("README.md", "generated"),
)
# Generated pages the workflow may publish, when the suite's generators wrote them.
GENERATED = ("README.rst", "static/description/index.html")


def path_problem(path, module, generated=()):
    """Why a repair may not write this path, or None."""
    if path in generated and path in {f"{module}/{page}" for page in GENERATED}:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_./@+-]+", path) or ".." in path.split("/") or not path.startswith(f"{module}/"):
        return f"change outside {module}/: {path}"
    inside = path[len(module) + 1:]
    for prefix, reason in FORBIDDEN:
        if inside == prefix or (prefix.endswith("/") and inside.startswith(prefix)):
            return f"{path}: {reason}"
    return None


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def version_tuple(version):
    return tuple(int(part) for part in re.findall(r"\d+", str(version)))


def manifest_problems(module):
    path = f"{module}/__manifest__.py"
    try:
        old = ast.literal_eval(git("show", f"HEAD:{path}"))
        with open(path) as handle:
            new = ast.literal_eval(handle.read())
        with open(f"{module}/readme/HISTORY.md") as handle:
            history = handle.read()
    except (OSError, ValueError, SyntaxError, subprocess.CalledProcessError) as error:
        return [f"manifest or readme/HISTORY.md unreadable: {error}"]
    problems = []
    before, after = old.pop("version", ""), new.pop("version", "")
    if old != new:
        problems.append("the manifest changed in more than its version (dependencies, data, price: a person's decision)")
    if version_tuple(after) <= version_tuple(before) or version_tuple(after)[:2] != version_tuple(before)[:2]:
        problems.append(f"the version was not raised ({before} -> {after})")
    elif not re.search(rf"^#+ .*(?<![\d.]){re.escape(after)}(?![\d.])", history, re.M):
        problems.append(f"readme/HISTORY.md has no entry for {after}")
    return problems


def failing(log_text):
    """The tests that failed. setUpClass comes with its class: the name alone would stand for all."""
    found = re.findall(r"(?:FAIL|ERROR): (?:Subtest )?(\S+)(?: \((\S+)\))?", log_text)
    return {f"{name} ({where})" if where and name.startswith(("setUp", "tearDown")) else name for name, where in found}


def module_outcome(log_text, status, before=frozenset()):
    """(passed?, detail) of the run of all the module's tests; <before>: failed without the repair."""
    failures = failing(log_text)
    new, old = sorted(failures - before), sorted(failures & before)
    known = f"; failed before the repair too: {', '.join(old[:15])}" if old else ""
    if new:
        return False, "failed: " + ", ".join(new[:15]) + known
    ran = sum(int(total) for _f, _e, total in re.findall(r"(\d+) failed, (\d+) error\(s\) of (\d+) tests", log_text))
    # Failed tests alone end Odoo with 1; a time limit or a crash is something else.
    if status != "0" and not (old and status == "1"):
        return False, f"Odoo ended with exit code {status}" + (" (time limit)" if status == "124" else "")
    if not ran:
        return False, "no test ran"
    return True, f"{ran} test(s) ran, none newly failed{known}" if old else f"{ran} test(s) passed"


def read(path):
    try:
        with open(path, errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def excerpt(text):
    lines = text.splitlines()
    interesting = [line for line in lines if re.search(r"(FAIL|ERROR): |Error|assert|failed, ", line)]
    return "\n".join((interesting[:40] + ["..."] + lines[-20:]) if interesting else lines[-30:])[-5000:]


def before(module, number, log, out_dir):
    text = read(log)
    outcome, detail = classify(text, number)
    if outcome == "failed":
        print("go")
        return
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "result.json"), "w") as handle:
        json.dump({
            "module": module, "number": int(number), "files": [],
            "verdict": "already_fixed" if outcome == "passed" else "not_started",
            "repro": f"{outcome} ({detail})", "log_excerpt": excerpt(text),
        }, handle, ensure_ascii=False, indent=2)
    print(f"{outcome}: {detail}")
    print("stop")


def main():
    if sys.argv[1] == "--before":
        return before(*sys.argv[2:6])
    if sys.argv[1] == "--failing":
        own = f"TestRepro{sys.argv[2]}"
        print("\n".join(sorted(name for name in failing(read(sys.argv[3])) if own not in name)))
        return
    module, number, repro_log, repro_status, module_log, module_status, out_dir = sys.argv[1:8]
    changes = [(code, path) for code, path in changed_paths() if not path.startswith(".hefaistos/")]
    if os.environ.get("CLAUDE_OUTCOME") == "failure" and not changes and not os.path.exists(".hefaistos/repair.json"):
        print("technical failure: Claude's step failed, no report and no change; no verdict")
        return

    generated = read(".hefaistos/generated").splitlines()
    problems, files = [], []
    for code, path in changes:
        problem = path_problem(path, module, generated)
        if not problem and ("D" in code or code[0] in "RC" or os.path.islink(path)):
            problem = f"{path}: deleted, renamed or a link"
        if problem:
            problems.append(problem)
        else:
            files.append(path)

    try:
        with open(".hefaistos/repair.json") as handle:
            report = json.load(handle)
        if not isinstance(report, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as error:
        report = {}
        problems.append(f".hefaistos/repair.json unreadable: {error}")
    claimed = report.get("verdict")
    if report and claimed not in VERDICTS:
        problems.append(f"unknown verdict in the report: {claimed!r}")

    repro_text, module_text = read(repro_log), read(module_log)
    outcome, detail = classify(repro_text, number)
    repro_ok = outcome == "passed" and repro_status == "0"
    module_ok, module_detail = module_outcome(
        module_text, module_status, frozenset(read(os.environ.get("FAILED_BEFORE", "")).splitlines()))

    verdict = claimed if claimed in ("needs_decision", "elsewhere") else "not_fixed"
    if claimed == "fixed":
        if not [path for path in files if path not in generated and not path.endswith((".md", "__manifest__.py"))]:
            problems.append("no code was changed")
        problems += manifest_problems(module)
        if not repro_ok:
            problems.append(f"the reproduction test does not pass ({outcome}: {detail})")
        if not module_ok:
            problems.append(f"the tests of the module do not pass ({module_detail})")
        if checks_problem():
            problems.append("the suite's pre-commit hooks do not pass")
        if not problems:
            verdict = "fixed"

    os.makedirs(os.path.join(out_dir, "files"), exist_ok=True)
    if files:
        git("add", "--intent-to-add", "--", *files)
    written = [path for path in files if path not in generated]
    diff = git("diff", "HEAD", "--", *written) if written else ""
    if verdict == "fixed":
        for path in files:
            dest = os.path.join(out_dir, "files", path)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(path, dest)
    result = {
        "module": module,
        "number": int(number),
        "verdict": verdict,
        "claimed": claimed,
        "problems": problems,
        "files": files,
        "generated": [path for path in files if path in generated],
        "modes": {path: "100755" if os.access(path, os.X_OK) else "100644" for path in files},
        "repro": f"{outcome} ({detail})",
        "module_tests": module_detail,
        "checks": checks_problem(),
        "report": report,
        "diff": diff[:20000] + ("\n... (cut)" if len(diff) > 20000 else ""),
        "log_excerpt": excerpt(module_text if repro_ok else repro_text),
    }
    with open(os.path.join(out_dir, "result.json"), "w") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps({k: result[k] for k in ("verdict", "claimed", "repro", "module_tests", "problems", "files")}, indent=2))


if __name__ == "__main__":
    main()

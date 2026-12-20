#!/usr/bin/env python3
"""Posts Codex's JSON review on the PR: no AI here, only the checks and the existing scripts.

Codex runs read-only and answers with JSON (argus/codex-schema.json). This script is the only
thing that writes: each finding goes through .argus/inline.py (which refuses a comment whose
`match` is not on a line the PR adds, and does not repost an existing thread), with the prefix
"[Codex]", and the summary through .argus/comment.sh. A finding on a line where Argus or Mentor
already commented is skipped. Informative: it never fails the job on a refused comment.

Usage (PR_NUMBER, HEAD_SHA and REPO come from the job): codex_post.py <codex-output.json>
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

BOTS = ("argus-terrabit[bot]", "mentor-terrabit[bot]")
SEVERITIES = {"blocking": "blocant", "important": "important", "minor": "minor"}
# A severity label Codex copies from REVIEW.md at the start of a body: the severity is added here.
LABEL = re.compile(r"^\W*(?:blocant|blocking|important|minor)\W*", re.IGNORECASE)
SLUG = re.compile(r"[^\w.-]+")
MAX_FINDINGS = 10
NEAR = 3  # lines: a Codex finding this close to a bot's comment on the same file is a duplicate


def validate(data) -> list[dict]:
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str):
        raise ValueError("no summary")
    out = []
    for f in (data.get("findings") or [])[:MAX_FINDINGS]:
        if not isinstance(f, dict):
            continue
        try:
            path, line = str(f["path"]).removeprefix("./"), int(f["line"])
            sev, match = f["severity"], str(f["match"])
            body = LABEL.sub("", str(f["body"]).strip(), count=1).strip()
        except (KeyError, TypeError, ValueError):
            continue
        rule = SLUG.sub("-", str(f.get("rule", "")))[:60].strip("-")
        if sev in SEVERITIES and path and line > 0 and match.strip() and body and rule:
            out.append({"path": path, "line": line, "sev": sev, "rule": rule, "match": match, "body": body})
    return out


def bot_comments(repo: str, pr: str) -> list[tuple[str, int]]:
    """(path, line) of every review comment of Argus or Mentor on the PR."""
    res = subprocess.run(
        ["gh", "api", "--paginate", f"repos/{repo}/pulls/{pr}/comments"],
        capture_output=True, text=True, check=False,
    )
    if res.returncode:
        print(f"::warning::Cannot read the PR's comments: {res.stderr.strip()}")
        return []
    # --paginate prints one JSON array per page.
    items = []
    dec = json.JSONDecoder()
    text, pos = res.stdout, 0
    while pos < len(text):
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text):
            break
        page, pos = dec.raw_decode(text, pos)
        items.extend(page)
    return [
        (c["path"], c.get("line") or c.get("original_line") or 0)
        for c in items
        if (c.get("user") or {}).get("login") in BOTS and not str(c.get("body", "")).startswith("[Codex]")
    ]


def main() -> int:
    repo, pr = os.environ["REPO"], os.environ["PR_NUMBER"]
    try:
        with open(sys.argv[1], encoding="utf-8") as fh:
            data = json.load(fh)
        findings = validate(data)
    except (OSError, ValueError) as exc:
        print(f"::warning::Codex's answer is unusable ({exc}): nothing posted.")
        return 0
    seen = bot_comments(repo, pr)
    posted = skipped = 0
    refused: list[dict] = []
    for f in findings:
        if any(p == f["path"] and abs(n - f["line"]) <= NEAR for p, n in seen):
            skipped += 1
            continue
        body = f"[Codex] [{SEVERITIES[f['sev']]}] {f['body']}"
        res = subprocess.run(
            [".argus/inline.py", "--path", f["path"], "--line", str(f["line"]),
             "--rule", f"codex-{f['rule']}", "--match", f["match"], "--body", body],
            capture_output=True, text=True, check=False,
        )
        print(res.stdout.strip() or res.stderr.strip())
        if res.returncode:
            refused.append(f)
        else:
            posted += 1
    summary = (
        f"[Codex] {data['summary'].strip()}\n\n"
        f"Constatări: {len(findings)} (comentate {posted}, deja semnalate de Argus {skipped}, "
        f"fără ancoră pe o linie adăugată {len(refused)}). Pilot informativ: nu schimbă verdictul lui Argus."
    )
    if refused:
        # Not lost: inline.py refused to anchor them, so they go in the summary.
        summary += "\n\nConstatări care nu au putut fi puse pe o linie a PR-ului:\n" + "\n".join(
            f"- [{SEVERITIES[f['sev']]}] `{f['path']}:{f['line']}`: {f['body']}" for f in refused
        )
    res = subprocess.run([".argus/comment.sh", summary], capture_output=True, text=True, check=False)
    if res.returncode:
        print(f"::warning::The summary was not posted: {res.stderr.strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

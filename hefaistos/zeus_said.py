#!/usr/bin/env python3
"""Zeus's last decision on a PR, as the output "said" of the gate (hefaistos.yml).

Environment: GITHUB_TOKEN (Hefaistos's app), GITHUB_REPOSITORY, PR, GITHUB_OUTPUT.
"""

import json
import os
import secrets
import urllib.request

ZEUS = "github-actions[bot]"
MARKER = "<!-- zeus -->"


def last_said(comments):
    said = [c["body"] for c in comments if c["user"]["login"] == ZEUS and c["body"].startswith(MARKER)]
    return said[-1][:20000] if said else ""


def main():
    comments, page = [], 1
    while True:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/issues/{int(os.environ['PR'])}"
            f"/comments?per_page=100&page={page}",
            headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]})
        batch = json.load(urllib.request.urlopen(request, timeout=60))
        comments += batch
        if len(batch) < 100:
            break
        page += 1
    said = last_said(comments)
    mark = secrets.token_hex(16)
    with open(os.environ["GITHUB_OUTPUT"], "a") as handle:
        handle.write(f"said<<{mark}\n{said}\n{mark}\n")
    print(f"Zeus's indications: {len(said)} characters")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""What the checker of mentor_full.yml left open, read from `.mentor-verify.json`.

    verify_left.py round VERIFY            fix=true|false in $GITHUB_OUTPUT: is a fix round needed
    verify_left.py left MODULES VERIFY     prints what keeps mentor-ok off: a number, or `?`

`round` counts the critical and major findings. `left` adds one for each module of
`.mentor-modules.json` the checker did not report (no object with a `findings` list): a
module nobody checked is not a clean one, so an empty or partial report cannot give
mentor-ok. A fix round is not started for such a module, the author has nothing to fix.
`?` means the report is missing or is not a list.
"""
from __future__ import annotations

import json
import os
import sys

SERIOUS = ("critic", "major")


def load(path: str):
    """The list in the file, or None when it is missing, broken or not a list."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, list) else None


def reports(data: list) -> dict:
    """module -> its findings, for the entries that are a report of a module."""
    found = {}
    for entry in data:
        if isinstance(entry, dict) and isinstance(entry.get("findings"), list):
            found[entry.get("module")] = [f for f in entry["findings"] if isinstance(f, dict)]
    return found


def serious(data: list | None) -> int:
    """The critical and major findings of the report; 0 when there is no report."""
    return sum(1 for findings in reports(data or []).values()
               for f in findings if f.get("severity") in SERIOUS)


def unchecked(modules: list | None, data: list) -> list:
    """The selected modules the checker did not report."""
    seen = reports(data)
    names = [m.get("module") for m in modules or [] if isinstance(m, dict)]
    return [name for name in names if name not in seen]


def main(argv: list) -> int:
    if len(argv) == 3 and argv[1] == "round":
        count = serious(load(argv[2]))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write(f"fix={'true' if count else 'false'}\n")
        print(f"{count} constatări critice sau majore")
        return 0
    if len(argv) == 4 and argv[1] == "left":
        data = load(argv[3])
        if data is None:
            print("?")
            return 0
        missing = unchecked(load(argv[2]), data)
        if missing:
            print("Module neverificate: " + ", ".join(str(m) for m in missing), file=sys.stderr)
        print(serious(data) + len(missing))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

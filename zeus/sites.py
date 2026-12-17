#!/usr/bin/env python3
"""Every place in the suites and in standard Odoo that a merged fix makes worth looking at.

    python3 -I zeus/sites.py <folder> <repository>     # writes <folder>/sites.json
    python3 -I zeus/sites.py --missing <folder>        # what decision.json left out; 1 when it did
    python3 -I zeus/sites.py --pair <folder> <first>   # the two judgements as first.json, second.json

Zeus judges whether a path still reaches the bug; this only makes sure that he saw them all. On
bitshop#4435 he stopped at the first path he found, twice, with the second one in the same suite.

From the diffs of the merged fixes, without tests:
  values    the fields of the repaired module that the changed lines name;
  triggers  the fields those methods wait for (@api.onchange, @api.depends, @api.constrains);
  methods   of the repaired module, changed by the fix or carrying one of the values.
A site is a function that calls one of the methods (not through super()), reads or writes one of
the values, or writes a trigger. Names found in too many functions are only listed
("too_common"): there he searches himself.
"""

import ast
import json
import os
import re
import sys

TOO_COMMON = 30
MAX_SITES = 80
# Standard methods: whoever calls create() says nothing about the fix.
GENERIC = {"create", "write", "unlink", "copy", "copy_data", "read", "search", "default_get", "init", "browse",
           "name_get", "name_search", "_auto_init", "setUp", "setUpClass", "_register_hook", "fields_get"}
SKIPPED = {"tests", "migrations", "static", "node_modules", "doc"}


def functions(tree):
    """(name, node) of each function, the nested ones within the outer one."""
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node
        else:
            yield from functions(node)


def parse(path):
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        return text, ast.parse(text)
    except (OSError, SyntaxError, ValueError):
        return "", None


def python_files(root):
    for folder, names, files in os.walk(root):
        names[:] = sorted(n for n in names if n not in SKIPPED and not n.startswith("."))
        for name in sorted(files):
            if name.endswith(".py") and name != "__manifest__.py":
                yield os.path.join(folder, name)


def changed(diff):
    """{path: changed lines} of the Python files of a fix, as repair.save_diff writes them."""
    found = {}
    for block in re.split(r"^### ", diff, flags=re.M)[1:]:
        head, _, patch = block.partition("\n")
        path = head.rsplit(" (", 1)[0]
        if path.endswith(".py") and not path.endswith(("__manifest__.py", "__init__.py")) \
                and not SKIPPED & set(path.split("/")):
            found[path] = [line[1:].strip() for line in patch.splitlines() if line[:1] in "+-" and line[1:].strip()]
    return found


def decorators(node):
    """The fields a method waits for."""
    return {arg.value.split(".")[0] for call in node.decorator_list
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and call.func.attr in ("onchange", "depends", "constrains")
            for arg in call.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)}


def symbols(changes, root="."):
    """(values, triggers, methods) of the fix."""
    modules = {path.split("/")[0] for path in changes}
    lines = "\n".join(line for found in changes.values() for line in found)
    words = set(re.findall(r"\w+", lines))
    parsed = [(os.path.relpath(path, root), *parse(path)) for module in sorted(modules)
              for path in python_files(os.path.join(root, module))]
    fields = {target.id for _path, _text, tree in parsed if tree for node in ast.walk(tree)
              if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
              and isinstance(node.value.func, ast.Attribute)
              and isinstance(node.value.func.value, ast.Name) and node.value.func.value.id == "fields"
              for target in node.targets if isinstance(target, ast.Name)}
    values, triggers, methods = fields & words, set(), set()
    for path, text, tree in parsed:
        # Short lines (else:, return res) are in every function.
        new = {line for line in changes.get(path, []) if len(line) > 15}
        for name, node in functions(tree) if tree else ():
            source = ast.get_source_segment(text, node) or ""
            touched = bool(new & {line.strip() for line in source.splitlines()})
            if touched:
                triggers |= decorators(node)
            if touched or any(re.search(rf"\b{re.escape(value)}\b", source) for value in values):
                methods.add(name)
    return values, triggers - values, {m for m in methods if m not in GENERIC and not m.startswith("__")}


def is_super(node):
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "super"


def uses(node, values, triggers, methods):
    """{(symbol, how): first line} in one function."""
    found = {}

    def add(symbol, how, line):
        found.setdefault((symbol, how), line)

    for item in ast.walk(node):
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute):
            if item.func.attr in methods and not is_super(item.func.value):
                add(item.func.attr, "calls", item.lineno)
        elif isinstance(item, ast.Attribute) and item.attr in values | triggers:
            if isinstance(item.ctx, ast.Store):
                add(item.attr, "writes", item.lineno)
            elif item.attr in values:
                add(item.attr, "reads", item.lineno)
        elif isinstance(item, ast.Dict):
            for key in item.keys:
                if isinstance(key, ast.Constant) and key.value in values | triggers:
                    add(key.value, "writes", key.lineno)
        elif isinstance(item, ast.Subscript) and isinstance(item.slice, ast.Constant) \
                and isinstance(item.slice.value, str) and item.slice.value in values | triggers:
            if isinstance(item.ctx, ast.Store):
                add(item.slice.value, "writes", item.lineno)
            elif item.slice.value in values:
                add(item.slice.value, "reads", item.lineno)
    return found


def collect(folder, repository):
    with open(os.path.join(folder, "context.json")) as handle:
        fixes = json.load(handle)["merged_fixes"]
    changes = {}
    for fix in fixes:
        with open(os.path.join(folder, "diffs", f"{fix['number']}.diff")) as handle:
            for path, lines in changed(handle.read()).items():
                changes.setdefault(path, []).extend(lines)
    values, triggers, methods = symbols(changes)
    words = values | triggers | methods
    wanted = re.compile(rf"\b(?:{'|'.join(map(re.escape, sorted(words)))})\b") if words else None
    roots = [(repository.split("/")[-1], ".")]
    suites = os.path.join(folder, "suite")
    roots += [(name, os.path.join(suites, name)) for name in sorted(os.listdir(suites))] if os.path.isdir(suites) else []
    sites = []
    for repo, root in roots if wanted else ():
        for path in python_files(root):
            with open(path, encoding="utf-8", errors="replace") as handle:
                if not wanted.search(handle.read()):
                    continue
            _text, tree = parse(path)
            for name, node in functions(tree) if tree else ():
                for (symbol, how), line in uses(node, values, triggers, methods).items():
                    sites.append({"repo": repo, "path": os.path.normpath(path), "line": line, "function": name,
                                  "symbol": symbol, "how": how})
    count = {}
    for site in sites:
        count.setdefault(site["symbol"], set()).add((site["path"], site["function"]))
    common = {symbol for symbol, found in count.items() if len(found) > TOO_COMMON}
    merged = {}
    for site in sites:
        if site["symbol"] in common:
            continue
        key = (site["repo"], site["path"], site["function"])
        entry = merged.setdefault(key, {"where": f"{site['path']}:{site['line']} ({site['function']})",
                                        "repo": site["repo"], "does": []})
        entry["does"].append(f"{site['how']} {site['symbol']} at line {site['line']}")
    listed = [{"id": n, **entry} for n, entry in enumerate(merged.values(), 1)]
    return {"values": sorted(values), "triggers": sorted(triggers), "methods": sorted(methods),
            "too_common": sorted(common), "cut": max(0, len(listed) - MAX_SITES), "sites": listed[:MAX_SITES]}


def missing(listed, decision):
    """What the decision leaves unanswered of the sites, as lines to read; [] when nothing."""
    cases = decision.get("cases") or []
    answers = {}
    for answer in decision.get("sites") or []:
        if isinstance(answer, dict):
            answers[answer.get("id")] = answer
    lines = []
    for site in listed:
        answer = answers.get(site["id"])
        case = (answer or {}).get("case")
        if not answer or not str(answer.get("why") or "").strip():
            lines.append(f"site {site['id']} has no answer: {site['where']}, {'; '.join(site['does'])}")
        elif isinstance(case, bool) or not isinstance(case, int) or not 0 <= case <= len(cases):
            lines.append(f"site {site['id']}: \"case\" must be the number of a case (1 to {len(cases)}) or 0")
    return lines


def read(path, default):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def pair(folder, first):
    """first.json and second.json for the comparison; "compare=false" when there is no second one."""
    path = os.path.join(folder, "decision.json")
    second = read(path, None)
    if os.path.exists(path):
        os.remove(path)  # the comparison writes the final one
    if not isinstance(second, dict):
        return "compare=false"
    for name, data in (("first", read(first, {})), ("second", second)):
        with open(os.path.join(folder, f"{name}.json"), "w") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
    return "compare=true"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[0] == "--pair":
        print(pair(argv[1], argv[2]))
        return 0
    if argv[0] == "--missing":
        folder = argv[1]
        decision = read(os.path.join(folder, "decision.json"), None)
        lines = missing(read(os.path.join(folder, "sites.json"), {}).get("sites") or [], decision) \
            if isinstance(decision, dict) else ["decision.json is missing or is not JSON"]
        print("\n".join(lines))
        return 1 if lines else 0
    data = collect(argv[0], argv[1])
    with open(os.path.join(argv[0], "sites.json"), "w") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    print(f"{len(data['sites'])} sites; values {data['values']}, triggers {data['triggers']}, "
          f"methods {data['methods']}, too common {data['too_common']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

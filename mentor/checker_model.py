#!/usr/bin/env python3
"""Alege modelul verificatorului Mentor după modulele din PR.

Verificatorul auditează fișa pe contabilitate RO (note Dr/Cr, conturi, bază legală), pe
concordanța cu codul și pe capturi. Partea contabilă cere modelul cel mai bun; restul (UI,
website, stoc fără valoare) îl face și Sonnet, la un cost mult mai mic.

Un modul e **contabil** dacă:
- suita lui e de contabilitate/localizare (repo-ul l10n_ro_ent, l10n-romania*, l10n-moldova);
- numele lui începe cu `l10n_` sau conține `account`;
- manifestul lui depinde direct de un modul contabil: `account*`, `l10n_*`, `stock_account`,
  `*_account*`, `hr_payroll*`, `hr_expense`;
- manifestul nu se poate citi (pe incertitudine se alege modelul mai bun).

Un modul necontabil **mare** (peste LARGE_CODE_LINES linii de Python + XML, fără teste, traduceri,
migrări, `static/lib` și `static/description`) cere și el `opus`: concordanța descriere ↔ cod e mai
grea pe multe modele și fluxuri. Pragul vine din review-urile Mentor (decembrie 2026, ~3.400 PR × modul):
peste 1.500 de linii, modulele necontabile au 21–27% constatări critice/majore, cât cele contabile medii;
sub 700, 7–14%.

Un singur modul care cere `opus` alege `opus` pentru toată verificarea; altfel `sonnet`.
`--override` (input-ul `checker-model` al workflow-ului) câștigă dacă nu e `auto`.

Folosire (din rădăcina repo-ului suitei):
    python3 mentor/checker_model.py .mentor-modules.json [--repo NUME] [--override auto|opus|sonnet]
Scrie pe stdout `model=<opus|sonnet>` (de pus în $GITHUB_OUTPUT) și motivul pe stderr.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

STRONG = "opus"
LIGHT = "sonnet"
ACCOUNTING_REPOS = re.compile(r"^(l10n[_-]ro[_-]ent|l10n-romania.*|l10n-moldova.*)$")
ACCOUNTING_DEPENDS = re.compile(r"^(account.*|l10n_.*|stock_account|.*_account.*|hr_payroll.*|hr_expense)$")
LARGE_CODE_LINES = 1500
SKIPPED_DIRS = ("tests", "i18n", "migrations", "upgrades", "static/lib", "static/description")


def code_lines(module_dir: Path) -> int:
    """Lines of Python and XML of the module, without tests, translations, migrations and vendored files."""
    total = 0
    for path in module_dir.rglob("*"):
        if path.suffix not in (".py", ".xml") or not path.is_file():
            continue
        rel = path.relative_to(module_dir).as_posix()
        if rel.startswith(tuple(d + "/" for d in SKIPPED_DIRS)):
            continue
        try:
            total += path.read_bytes().count(b"\n")
        except OSError:
            continue
    return total


def strong_reason(module: str, root: Path) -> str | None:
    """Why the module needs the strong model (accounting or large), or None."""
    if module.startswith("l10n_") or "account" in module:
        return f"{module}: numele"
    path = root / module / "__manifest__.py"
    try:
        manifest = ast.literal_eval(path.read_text(encoding="utf-8"))
        depends = manifest.get("depends", [])
    except (OSError, ValueError, SyntaxError, AttributeError):
        return f"{module}: manifest ilizibil"
    hits = [dep for dep in depends if isinstance(dep, str) and ACCOUNTING_DEPENDS.match(dep)]
    if hits:
        return f"{module}: depinde de {', '.join(hits)}"
    lines = code_lines(root / module)
    if lines > LARGE_CODE_LINES:
        return f"{module}: mare ({lines} linii Python + XML > {LARGE_CODE_LINES})"
    return None


def choose(modules: list[str], root: Path, repo: str = "", override: str = "auto") -> tuple[str, str]:
    if override in (STRONG, LIGHT):
        return override, f"impus prin input ({override})"
    if repo and ACCOUNTING_REPOS.match(repo):
        return STRONG, f"suita {repo} e de contabilitate"
    reasons = [r for r in (strong_reason(m, root) for m in modules) if r]
    if reasons:
        return STRONG, "; ".join(reasons)
    return LIGHT, "niciun modul contabil sau mare"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("modules_json")
    parser.add_argument("--repo", default="")
    parser.add_argument("--override", default="auto")
    args = parser.parse_args()
    try:
        data = json.loads(Path(args.modules_json).read_text(encoding="utf-8"))
        modules = [m["module"] if isinstance(m, dict) else m for m in data]
    except (OSError, ValueError, KeyError, TypeError):
        print(f"model={STRONG}")
        print("lista de module nu se poate citi: modelul mai bun", file=sys.stderr)
        return 0
    model, reason = choose(modules, Path.cwd(), args.repo, args.override.strip().lower())
    print(f"model={model}")
    print(f"Verificatorul rulează pe {model}: {reason}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

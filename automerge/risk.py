#!/usr/bin/env python3
"""Clasifică riscul unui PR al unei suite din diff-ul lui: `risk-low` sau `risk-high`.

Fără AI și fără să citească sensul codului: doar reguli mecanice pe fișierele și pe liniile
adăugate. Un PR e `risk-low` doar dacă TOATE regulile de mai jos sunt îndeplinite; la prima
nesiguranță e `risk-high`. Primul pas spre automerge fără om: aici doar clasifică (și, cu
--apply, pune eticheta); `decide.py` nu o folosește încă.

Reguli (risk-low):
- schimbă codul unui singur modul (primul director al căii);
- modulul nu e unul sensibil (contabilitate, stoc valorizat, plăți, declarații, localizare RO);
- nu atinge `security/`, `migrations/`, `__manifest__.py` altfel decât la `version`;
- codul schimbat e doar `.py` din `models/`, `wizard/`, `report/` (allowlist: XML, CSV, JS, hook-uri,
  `controllers/` și orice alt tip de fișier fac PR-ul `risk-high`); fără fișiere șterse sau redenumite
  în afara documentației și testelor. `controllers/` nu e în allowlist: o rută HTTP e expusă din afară
  (`auth="public"`, `auth="none"`, `csrf=False`), iar chiar o reparație mică în ea schimbă ce vede un
  vizitator neautentificat; un tipar pe linii ar scăpa decoratorii scriși pe mai multe rânduri;
- liniile adăugate în cod nu conțin SQL brut, `sudo`/`with_user`/`SUPERUSER_ID`, `commit`,
  `_auto_init`, `ir.rule`, `unlink`, `eval`/`exec`, rețea sau procese, modele financiare sau de
  sistem, nici câmp nou (`fields.`) sau model nou (`_name =`); liniile șterse nu scot verificări de
  acces sau validări (`has_group`, `check_access`, `raise`, `constrains`, `groups=`, ...);
- testele nu se slăbesc: niciun fișier din `tests/` nu e șters, redenumit sau ilizibil, nu pierde
  nicio linie (o aserțiune modificată e o linie ștearsă plus una adăugată) și nu primește `skip`,
  `expectedFailure` sau un `return` gol; testul și reparația vin de la același agent, deci un test
  existent se poate doar extinde;
- cel puțin un test (`tests/test_*.py`) e nou sau extins cu linii adăugate;
- cel mult MAX_CODE_FILES fișiere de cod și MAX_CODE_LINES linii de cod schimbate
  (testele, documentația și fișierele generate nu se numără).

Folosire: python3 risk.py <owner/repo> <număr PR> [--apply]
Ieșire: JSON {"risk": "low|high", "reasons": [...]}; --apply pune eticheta risk-low/risk-high.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
import urllib.request

API = "https://api.github.com"
MAX_CODE_FILES = 3
MAX_CODE_LINES = 80
LABELS = {"low": "risk-low", "high": "risk-high"}

# Module al căror nume arată că ating banii, stocul valorizat sau declarațiile: mereu risk-high.
SENSITIVE_MODULE = re.compile(
    r"account|l10n|valuation|payment|invoice|saga|winmentor|anaf|efactura|e_factura|d\d{3}|bank|fiscal|tax|vat|"
    r"scenario|saft|intrastat|transport|payroll|salary|currency|reconcil|ramburs|cash|revolut|stripe|paypal|"
    r"netopia|euplatesc|mobilpay|commission|margin|price|stock|sale|purchase|"
    r"(^|_)(pos|cod|edi|uit)(_|$)",
    re.IGNORECASE,
)
# Linii adăugate care fac un PR risk-high chiar într-un modul nesensibil.
RISKY_LINE = [
    (re.compile(r"\bcr\.(execute\w*|copy_\w+)\b|\bSQL\("), "SQL brut"),
    (re.compile(r"\.sudo\(|\.with_user\(|\bSUPERUSER_ID\b|\benv\.su\b|\bbase\.user_(root|admin)\b"), "drepturi ridicate"),
    (re.compile(r"\.commit\(|\bcr\.rollback\b"), "commit sau rollback explicit"),
    (re.compile(r"_auto_init|def init\(self\)"), "inițializare de schemă"),
    (re.compile(r"\bir\.rule\b|ir\.model\.access"), "reguli de acces"),
    (re.compile(r"=\s*fields\.\w+\("), "câmp nou"),
    (re.compile(r"^\s*_name\s*="), "model nou"),
    (re.compile(r"\.unlink\(|\beval\(|\bexec\(|\bsafe_eval\b|__import__|\bsubprocess\b|\bos\.(system|popen)\b"),
     "ștergere sau cod dinamic"),
    (re.compile(r"\brequests\.|\burllib\b|\bhttpx\b|\bsocket\b|\bopen\("), "rețea sau fișiere"),
    (re.compile(r"['\"](account\.|payment\.|stock\.(quant|move|valuation)|res\.partner\.bank|res\.users|"
                r"res\.groups|ir\.(cron|actions\.server|config_parameter|model\.access|rule))"), "model financiar sau de sistem"),
]
# Linii șterse care scot o verificare: dispare un control de acces sau o validare.
REMOVED_GUARD = re.compile(
    r"has_group|check_access|check_rights|_check_company|ensure_one|\braise\b|@api\.constrains|_sql_constraints|"
    r"groups\s*=|\bif\b.*\b(user|uid|group)\b"
)
# Codul care poate rămâne risk-low: doar Python din aceste directoare ale modulului.
# `controllers/` lipsește intenționat: rutele HTTP sunt expuse din afară (auth="public"/"none", csrf=False).
CODE_PATH = re.compile(r"^[^/]+/(models|wizards?|reports?)/([^/]+/)*[^/]+\.py$|^[^/]+/__init__\.py$")
DOC_PATH = re.compile(
    r"^([^/]+/)?README\.(rst|md)$|^[^/]+/(readme/|static/description/|i18n/)|^[^/]+/FISA_CONSULTANT\.md$|"
    r"^[^/]+/.*\.pot?$"
)
TEST_PATH = re.compile(r"^[^/]+/tests/")
# Linii adăugate într-un test care îl dezactivează fără să șteargă nimic.
WEAKENED_TEST_LINE = re.compile(r"\bskip(If|Unless|Test)?\b|expectedFailure|^\s*return\s*$")
SENSITIVE_PATH = re.compile(r"(^|/)(security|migrations)/")


def api(path: str, token: str, method: str = "GET", data: dict | None = None):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(data).encode() if data else None)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Authorization", f"Bearer {token}")
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read() or b"null")


def pr_files(repo: str, number: int, token: str) -> list[dict]:
    files, page = [], 1
    while True:
        batch = api(f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}", token)
        files += batch
        if len(batch) < 100:
            return files
        page += 1


def added_lines(patch: str) -> list[str]:
    return [line[1:] for line in (patch or "").splitlines() if line.startswith("+") and not line.startswith("+++")]


def manifest_only_version(patch: str) -> bool:
    """În `__manifest__.py` se schimbă doar rândul `version`."""
    changed = [line[1:].strip() for line in (patch or "").splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")]
    return bool(changed) and all(line.startswith('"version"') or line.startswith("'version'") for line in changed)


def classify(files: list[dict]) -> tuple[str, list[str]]:
    """files: lista din API-ul GitHub (filename, status, additions, deletions, patch)."""
    reasons: list[str] = []
    modules: set[str] = set()
    code_files = 0
    code_lines = 0
    has_test = False

    for item in files:
        path = item["filename"]
        previous = item.get("previous_filename")
        patch = item.get("patch")
        status = item.get("status", "modified")
        top = path.split("/", 1)[0]
        if "/" not in path or top.startswith("."):
            reasons.append(f"fișier în afara modulelor: {path}")
            continue
        if previous and not (DOC_PATH.search(previous) or TEST_PATH.search(previous)):
            reasons.append(f"{previous}: fișier redenumit sau mutat în {path}")
        if path.endswith("__manifest__.py"):
            modules.add(top)
            if not manifest_only_version(patch or ""):
                reasons.append(f"{path}: manifestul se schimbă și în altceva decât versiunea")
            continue
        if DOC_PATH.search(path):
            continue
        modules.add(top)
        if SENSITIVE_PATH.search(path):
            reasons.append(f"{path}: securitate sau migrare")
        if TEST_PATH.search(path):
            # Testul și reparația vin de la același agent: un test existent se poate doar extinde.
            if status == "removed":
                reasons.append(f"{path}: fișier de test șters")
            elif status == "renamed" or previous:
                reasons.append(f"{path}: fișier de test redenumit sau mutat")
            elif patch is None:
                reasons.append(f"{path}: diff de test prea mare sau binar, nu se poate citi")
            else:
                lines = [line for line in patch.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")]
                if item.get("deletions", 0) or any(line.startswith("-") for line in lines):
                    reasons.append(f"{path}: test existent cu linii șterse sau modificate (poate slăbi o aserțiune)")
                elif any(line.startswith("+") and WEAKENED_TEST_LINE.search(line[1:]) for line in lines):
                    reasons.append(f"{path}: test dezactivat (skip, expectedFailure sau return)")
                elif re.search(r"tests/test_[^/]+\.py$", path) and (status == "added" or item.get("additions", 0)):
                    has_test = True
            continue
        code_files += 1
        code_lines += item.get("additions", 0) + item.get("deletions", 0)
        if status == "removed":
            reasons.append(f"{path}: fișier de cod șters")
        if not CODE_PATH.search(path):
            reasons.append(f"{path}: tip de fișier sau director în afara allowlist-ului (doar .py din models, wizard, report)")
            continue
        if patch is None:
            reasons.append(f"{path}: diff prea mare sau binar, nu se poate citi")
            continue
        for line in (patch or "").splitlines():
            text = line[1:]
            if line.startswith("+") and not text.lstrip().startswith("#"):
                for pattern, label in RISKY_LINE:
                    if pattern.search(text):
                        reasons.append(f"{path}: {label}")
                        break
            elif line.startswith("-") and REMOVED_GUARD.search(text) and not text.lstrip().startswith("#"):
                reasons.append(f"{path}: linie ștearsă care poate scoate o verificare")

    if len(modules) != 1:
        reasons.append(f"atinge {len(modules)} module" if modules else "nu atinge niciun modul")
    for module in modules:
        if SENSITIVE_MODULE.search(module):
            reasons.append(f"modul sensibil: {module}")
    if code_files == 0:
        reasons.append("nu schimbă cod, doar teste sau documentație")
    if not has_test:
        reasons.append("nu adaugă și nu extinde niciun test")
    if code_files > MAX_CODE_FILES:
        reasons.append(f"{code_files} fișiere de cod (maxim {MAX_CODE_FILES})")
    if code_lines > MAX_CODE_LINES:
        reasons.append(f"{code_lines} linii de cod schimbate (maxim {MAX_CODE_LINES})")

    reasons = list(dict.fromkeys(reasons))
    return ("high" if reasons else "low"), reasons


def apply_label(repo: str, number: int, risk: str, token: str) -> None:
    labels = {lab["name"] for lab in api(f"/repos/{repo}/issues/{number}/labels", token)}
    for name in set(LABELS.values()) - {LABELS[risk]}:
        if name in labels:
            api(f"/repos/{repo}/issues/{number}/labels/{urllib.parse.quote(name)}", token, method="DELETE")
    if LABELS[risk] not in labels:
        api(f"/repos/{repo}/issues/{number}/labels", token, method="POST", data={"labels": [LABELS[risk]]})


def main(argv: list[str]) -> int:
    args = [arg for arg in argv if not arg.startswith("--")]
    if len(args) != 2:
        print(__doc__)
        return 2
    repo, number = args[0], int(args[1])
    token = os.environ.get("GITHUB_TOKEN") or os.environ["READ_TOKEN"]
    risk, reasons = classify(pr_files(repo, number, token))
    print(json.dumps({"repo": repo, "pr": number, "risk": risk, "reasons": reasons}, ensure_ascii=False))
    if "--apply" in argv:
        apply_label(repo, number, risk, os.environ.get("LABEL_TOKEN") or token)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

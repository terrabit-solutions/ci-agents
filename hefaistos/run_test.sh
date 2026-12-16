#!/usr/bin/env bash
# Runs Hefaistos's reproduction test: the class TestRepro<issue> of the module under test,
# by updating the module (at_install and post_install tests both run) on the database the
# job prepared. Called by Claude as `.hefaistos/run_test.sh` (no arguments) and once more by
# the workflow, which decides the verdict on that last run. With `all` (repairs) it runs every
# test of the module instead.
#
# The module and the issue number come from .hefaistos/target ("<module> <number>"),
# written by the workflow. Odoo runs with a clean environment: only what it needs to reach
# the database, none of the job's tokens. The full log goes to .hefaistos/logs/, the
# output here is filtered (failures, tracebacks, the summary line).
set -uo pipefail
cd "$(dirname "$0")/.."
read -r MODULE NUMBER < .hefaistos/target
[[ "$MODULE" =~ ^[a-z0-9_]+$ && "$NUMBER" =~ ^[0-9]+$ ]] || { echo "bad .hefaistos/target"; exit 2; }
TAGS="/${MODULE}:TestRepro${NUMBER}"
LIMIT=900
case "${1:-}" in
  "") ;;
  all) TAGS="/${MODULE}"; LIMIT=2400 ;;
  *) echo "usage: .hefaistos/run_test.sh [all]"; exit 2 ;;
esac
FILE="$MODULE/tests/test_repro_${NUMBER}.py"
[ -f "$FILE" ] || { echo "Missing $FILE: write the test there first."; exit 2; }
mkdir -p .hefaistos/logs
n=$(find .hefaistos/logs -name 'run-*.log' | wc -l)
LOG=".hefaistos/logs/run-$((n + 1)).log"
ODOO=$(command -v odoo)
# Only the PG* variables that are set: Odoo 19 reads them as options, and an empty
# PGPORT fails int("") before Odoo starts.
pgenv=()
for v in PGHOST PGPORT PGUSER PGPASSWORD; do
  [ -n "${!v:-}" ] && pgenv+=("$v=${!v}")
done
# HOME (Odoo's filestore) in the workspace, not in /tmp: what a run started by Claude leaves in
# /tmp was gone at the workflow's own run, while the database still listed the asset bundles,
# and a browser test that passed for Claude failed at the verdict (bitshop, run 49890922847).
mkdir -p .hefaistos/home
env -i PATH="$PATH" HOME="$PWD/.hefaistos/home" LANG=C.UTF-8 \
  ODOO_RC="$ODOO_RC" PGDATABASE="$PGDATABASE" ${pgenv[@]+"${pgenv[@]}"} \
  timeout "$LIMIT" "$ODOO" -d "$PGDATABASE" -u "$MODULE" --test-enable \
    --test-tags "$TAGS" --http-interface=127.0.0.1 \
    --stop-after-init > "$LOG" 2>&1
status=$?
echo "Log: $LOG (exit $status)"
grep -nE "(FAIL|ERROR): |Traceback|Error:|AssertionError|failed, [0-9]+ error|Ran [0-9]+ test|tests? .*(passed|failed)|SyntaxError|ImportError|ModuleNotFoundError" "$LOG" | head -n 60
echo "--- last lines"
tail -n 40 "$LOG"
exit $status

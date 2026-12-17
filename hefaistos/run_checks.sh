#!/usr/bin/env bash
# The suite's own pre-commit hooks on the files Hefaistos changed, as the workflow "pre-commit"
# of the suite runs them on the PR. Without arguments, from the root of the checkout:
#
#   .hefaistos/run_checks.sh            # 0: clean; 1: something is left to correct
#   .hefaistos/run_checks.sh --install  # the hooks' environments, before Claude starts
#
# The first pass lets the hooks that format correct the files; the second one decides. What a
# hook writes in any other file is undone: Hefaistos may not publish it.
set -u
cd "$(dirname "$0")/.." || exit 1
read -r module number < .hefaistos/target
venv="${HEFAISTOS_PRE_COMMIT:-${RUNNER_TEMP:-/tmp}/pre-commit-venv}"
python=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
export PRE_COMMIT_HOME="${CI_CACHE_DIR:-$venv}/pre-commit-hefaistos-$python"
export SKIP=oca-gen-addon-readme
# Claude's step has its own HOME, without the container's safe.directory.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'

if [ "${1:-}" = --install ]; then
  for attempt in 1 2 3; do
    python3 -m venv "$venv" && "$venv/bin/pip" install -q pre-commit && "$venv/bin/pre-commit" install-hooks && exit 0
    echo "attempt $attempt failed"; sleep 15
  done
  exit 1
fi

changed() {
  python3 -I .ci-agents/hefaistos/check_result.py --changed
}

changed > .hefaistos/checked
files=()
while IFS= read -r path; do files+=("$path"); done < .hefaistos/checked
# In a repair the test is already committed: the PR has it too.
for path in "$module/tests/test_repro_$number.py" "$module/tests/__init__.py"; do
  [ -f "$path" ] && ! grep -qxF -- "$path" .hefaistos/checked && files+=("$path")
done
[ ${#files[@]} -gt 0 ] || { echo "nothing changed, nothing to check"; exit 0; }
cp -p "$module/tests/test_repro_$number.py" .hefaistos/test_before 2>/dev/null
cp -p "$module/tests/__init__.py" .hefaistos/init_before 2>/dev/null

"$venv/bin/pre-commit" run --color=never --files "${files[@]}" > .hefaistos/checks-first.log 2>&1
"$venv/bin/pre-commit" run --color=never --files "${files[@]}" > .hefaistos/checks.log 2>&1
status=$?
sed -i.bak $'s/\x1b\\[[0-9;]*m//g' .hefaistos/checks.log  # pylint's configuration asks for colours

# Undo what the hooks wrote outside the files of this run.
changed | while IFS= read -r path; do
  grep -qxF -- "$path" .hefaistos/checked && continue
  git checkout -q -- "$path" 2>/dev/null || rm -f -- "$path"
done

grep -vE '(Passed|Skipped)$' .hefaistos/checks.log | tail -n 80
[ $status -eq 0 ] && echo "pre-commit: clean (${#files[@]} files)" || echo "pre-commit: NOT clean"
[ $status -eq 0 ]

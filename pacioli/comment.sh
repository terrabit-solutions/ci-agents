#!/usr/bin/env bash
# The only way Pacioli may post: one PR comment, its text as one argument. It must open with
# "## Verificare Pacioli" and have exactly one line "Verdict: OK | De corectat | De clarificat |
# Fără obiect"; the reviewed commit is appended here, never written by Claude. This is the
# verdict Argus's needs-pacioli gate reads; release.sh takes the label off when it passes.
set -euo pipefail
[ $# -eq 1 ] || { echo 'usage: .pacioli/comment.sh "<comment>"' >&2; exit 2; }
case "$1" in
  "## Verificare Pacioli"$'\n'*) ;;
  *) echo 'The comment must start with the line "## Verificare Pacioli".' >&2; exit 2 ;;
esac
if grep -qiE '^[[:space:]]*commit:' <<< "$1"; then
  echo 'No "Commit:" line: the script adds it.' >&2
  exit 2
fi
if [ "$(grep -ciE '^[[:space:]]*verdict:' <<< "$1")" != 1 ] ||
   ! grep -qxE 'Verdict: (OK|De corectat|De clarificat|Fără obiect)' <<< "$1"; then
  echo 'Exactly one line "Verdict: OK", "Verdict: De corectat", "Verdict: De clarificat" or "Verdict: Fără obiect", with nothing else on it.' >&2
  exit 2
fi
if [ -e "${RUNNER_TEMP:?RUNNER_TEMP is not set}/pacioli-verdict" ]; then
  echo 'The verdict was already posted: one comment per run.' >&2
  exit 2
fi
gh pr comment "${PR_NUMBER:?PR_NUMBER is not set}" \
  --body "$1"$'\n\n'"Commit: ${HEAD_SHA:?HEAD_SHA is not set}"
sed -n 's/^Verdict: //p' <<< "$1" > "$RUNNER_TEMP/pacioli-verdict"

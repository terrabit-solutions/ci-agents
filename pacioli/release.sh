#!/usr/bin/env bash
# Run by the workflow after Pacioli, never by Claude: takes needs-pacioli off the PR when the
# verdict passes (OK, Fără obiect) and the PR is still at the commit Pacioli checked. With De
# corectat or De clarificat the label stays and the PR waits for a fix or for an accountant.
#   release.sh "<verdict>"      environment: GH_TOKEN, REPO, PR_NUMBER, HEAD_SHA
set -euo pipefail
case "${1:-}" in
  OK|"Fără obiect") ;;
  *) echo "Verdict: ${1:-none}. needs-pacioli stays."; exit 0 ;;
esac
head=$(gh api "repos/$REPO/pulls/$PR_NUMBER" --jq .head.sha)
if [ "$head" != "$HEAD_SHA" ]; then
  echo "The PR moved to $head; the verdict is for $HEAD_SHA. needs-pacioli stays."
  exit 0
fi
if gh api "repos/$REPO/issues/$PR_NUMBER/labels" --paginate --jq '.[].name' | grep -qx needs-pacioli; then
  gh api -X DELETE "repos/$REPO/issues/$PR_NUMBER/labels/needs-pacioli" --silent
  echo "Verdict: $1. needs-pacioli removed."
fi

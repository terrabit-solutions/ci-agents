#!/usr/bin/env bash
# Run by the workflow after Pacioli, never by Claude: on De clarificat it asks the consultant
# (the GitHub login in terrabit-claude, ci-agents/pacioli/consultant) for a review of the PR.
# The questions are in Pacioli's comment; the consultant's review starts Pacioli again.
#   ask.sh "<verdict>" "<login>"      environment: GH_TOKEN, REPO, PR_NUMBER
set -euo pipefail
[ "${1:-}" = "De clarificat" ] || exit 0
if [ -z "${2:-}" ]; then
  echo "::warning::No consultant configured: nobody was asked."
  exit 0
fi
if gh api -X POST "repos/$REPO/pulls/$PR_NUMBER/requested_reviewers" -f "reviewers[]=$2" --silent; then
  echo "Asked the consultant for a review."
else
  echo "::warning::GitHub refused the review request to the consultant: ask them by hand."
fi

#!/usr/bin/env bash
# What the consultant wrote on the PR (reviews, their line comments, PR comments), oldest
# first, for Pacioli to read. Empty when they wrote nothing.
#   consultant_answers.sh "<login>"      environment: GH_TOKEN, REPO, PR_NUMBER
set -euo pipefail
[ -n "${1:-}" ] || exit 0
export CONSULTANT="$1"
pick='.[] | select(.user.login == env.CONSULTANT and (.body // "") != "")'
{
  gh api --paginate "repos/$REPO/pulls/$PR_NUMBER/reviews" --jq "$pick | {at: .submitted_at, on: .commit_id, body}"
  gh api --paginate "repos/$REPO/pulls/$PR_NUMBER/comments" --jq "$pick | {at: .created_at, on: \"\(.path):\(.line // .original_line)\", body}"
  gh api --paginate "repos/$REPO/issues/$PR_NUMBER/comments" --jq "$pick | {at: .created_at, on: \"PR\", body}"
} | python3 -I -c '
import json, sys
for a in sorted(map(json.loads, sys.stdin), key=lambda a: a["at"]):
    print("### %(at)s, %(on)s\n\n%(body)s\n" % a)
'
